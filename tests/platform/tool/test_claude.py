"""`claude connect|sync|watch|service|setup-token` (11-agent-access.md sections 8.4 and 8.5).

The local Claude login is read from a `security` stand-in and from credential files; a canary refresh token in every
document must never reach any output, request, file or log. `setup-token` drives the login-CLI double in a PTY."""

from __future__ import annotations

import json
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.login_cli import codes
from agent_platform import claude, credentials, ownlogins, subaddresses, subscriptions
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.log.wraps import CRED, WrapSlot
from agent_runner.crypto.subaddress import open_owner_address, seal_owner_address
from agent_runner.quota import account as accounts
from agent_runner.quota import reader

from .conftest import Profile, Tool, pair_user
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, User
from .test_admit import team
from .test_credkey import seal
from .test_subscriptions import _opened_for, sealed, stored

CANARY = "canary-refresh-" + "q" * 40
TOKEN = "claude-access-" + "a" * 40


@pytest.fixture(autouse=True)
def local_login(tool: Tool) -> Path:
    """The computer's Claude Code names the account it is signed in with (`LOCAL_ADDRESS`), as every login does; a
    test of one that names none removes the file."""
    return _local(tool, _oauth_account())


@pytest.fixture(autouse=True)
def named_login(profile: Profile) -> None:
    """The provider names the account of the computer's login (`TOKEN` and its renewals) and refuses every other token,
    as it does a setup token; a test of a refused login sets `_refuses`."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"].startswith(f"Bearer {TOKEN}"):
            return _profile_of(ACCOUNT, LOCAL_ADDRESS)(request)
        return _refuses(request)

    profile.answer = answer


def _refuses(request: httpx.Request) -> httpx.Response:
    return httpx.Response(403, json={"error": {"type": "permission_error"}})


def login(token: str = TOKEN, expires_ms: int | None = None, **extra: object) -> dict[str, Any]:
    expires = int(time.time() * 1000) + 3_600_000 if expires_ms is None else expires_ms
    oauth = {"accessToken": token, "refreshToken": CANARY, "expiresAt": expires, "scopes": ["user:inference"]}
    return {"claudeAiOauth": {**oauth, **extra}}


def stored_body(hub: HubFake, user: User, kind: str = claude.KIND) -> dict[str, Any]:
    record = hub.credentials[(user.id, kind)]["record"]
    epoch = record["header"]["epoch"]
    body = parse_json(open_credential(user.cred_keys[epoch], record, user.identity.sig_public()))
    assert isinstance(body, dict)
    return body


def _told(record_id: str, use: object = "own_sessions") -> dict[str, Any]:
    """What an answer says of the record that holds the login (`credentials.whom`); `use` names the own sessions or
    leaves them out."""
    step = f"agent-platform subscriptions use --id {record_id} --org <org_id>"
    if use == "own_sessions":
        return {"subscription_id": record_id, "use": use, "next": step}
    return {"subscription_id": record_id, "use": use, "own_sessions": False, "next": credentials.OWN_USE + step}


def _first_id(hub: HubFake, user: User) -> str:
    """The ID of the record `claude connect` created."""
    return str(hub.credentials[(user.id, claude.KIND)]["record"]["header"]["id"])


def _sent_address(hub: HubFake, user: User) -> str:
    """The address the last write brought for its owner beside the record (ADR-1892 section 6e)."""
    sent = hub.addresses[(user.id, claude.KIND)]["address"]
    record_id = hub.credentials[(user.id, claude.KIND)]["record"]["header"]["id"]
    key = user.cred_keys[sent["epoch"]]
    return open_owner_address(key, owner_id=user.id, epoch=sent["epoch"], record_id=record_id, sealed=sent["sealed"])


def no_canary_anywhere(tool: Tool, hub: HubFake, *outputs: object) -> None:
    assert all(CANARY.encode() not in body for body in hub.bodies)
    for path in tool.root.rglob("*"):
        if path.is_file() and "keychain" not in path.parts and path.name != ".credentials.json":
            assert CANARY not in path.read_text(errors="replace"), path
    assert CANARY not in json.dumps(outputs)


def test_connect_from_the_keychain(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    assert (code, document["stored"], document["kind"], document["version"]) == (0, True, "login_token", 1)
    body = stored_body(hub, account)
    assert body["token"] == TOKEN
    assert body["kind"] == "login_token"
    assert body["email"] == LOCAL_ADDRESS
    assert _sent_address(hub, account) == LOCAL_ADDRESS
    assert set(body) == {"token", "email", "kind", "expires_at"}
    assert TOKEN not in json.dumps(document)
    assert document | _told(_first_id(hub, account)) == document  # whom the new record serves
    no_canary_anywhere(tool, hub, document)
    log = tool.security_log.read_text()
    assert "find-generic-password -s Claude Code-credentials" in log
    assert "add-generic-password -U -s Claude" not in log
    # status shows kind and expiry of the stored token
    status = tool.run("status")[1]
    row = next(item for item in status["credentials"] if item["kind"] == "claude_subscription")
    assert (row["token_kind"], row["expires_at"]) == ("login_token", body["expires_at"])


def test_connect_from_the_file_when_the_keychain_has_none(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_file(login())
    document = tool.run("claude", "connect")[1]
    assert document["stored"] is True
    no_canary_anywhere(tool, hub, document)


def test_file_on_linux(tool: Tool) -> None:
    tool.claude_file(login())
    assert claude.read_login(tool.env, platform="linux")[0] == TOKEN


def test_default_credentials_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert claude.credentials_file({}) == tmp_path / ".claude" / ".credentials.json"


def test_unreadable_keychain_program_falls_back(tool: Tool, tmp_path: Path) -> None:
    broken = tmp_path / "security"
    broken.write_text("not a program")
    broken.chmod(0o755)
    tool.claude_file(login())
    assert claude.read_login({**tool.env, "AGENT_PLATFORM_SECURITY": str(broken)}, platform="darwin")[0] == TOKEN


@pytest.mark.parametrize(
    "document",
    [
        "{not json " + CANARY,
        {"other": {}},
        {"claudeAiOauth": {"accessToken": 5, "refreshToken": CANARY, "expiresAt": 1}},
        {"claudeAiOauth": {"accessToken": "has space", "refreshToken": CANARY, "expiresAt": 1}},
        {"claudeAiOauth": {"accessToken": TOKEN, "refreshToken": CANARY, "expiresAt": True}},
        {"claudeAiOauth": {"accessToken": TOKEN, "refreshToken": CANARY, "expiresAt": "soon"}},
        {"claudeAiOauth": {"accessToken": TOKEN, "refreshToken": CANARY}},
    ],
)
def test_parse_failures_report_no_content(tool: Tool, hub: HubFake, account: User, document: object) -> None:
    tool.claude_keychain(document) if not isinstance(document, str) else tool.claude_file(document)
    code, result = tool.run("claude", "connect")
    assert (code, result["error"]) == (1, "claude_login_missing")
    assert set(result) == {"ok", "error", "next"}
    no_canary_anywhere(tool, hub, result)


def test_missing_login(tool: Tool, account: User) -> None:
    assert tool.run("claude", "connect")[1]["error"] == "claude_login_missing"


def test_expired_login(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login(expires_ms=1000))
    result = tool.run("claude", "sync")[1]
    assert result["error"] == "claude_login_expired"
    assert "setup-token" in result["next"]
    no_canary_anywhere(tool, hub, result)


def test_sync_stores_only_changes(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert tool.run("claude", "sync")[1] == {
        "ok": True,
        "stored": False,
        "reason": "unchanged",
        "kind": "login_token",
        "expires_at": stored_body(hub, account)["expires_at"],
        "email": LOCAL_ADDRESS,
        **_told(_first_id(hub, account)),
    }
    tool.claude_keychain(login(token=TOKEN + "b"))
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["version"]) == (True, 2)
    assert stored_body(hub, account)["token"] == TOKEN + "b"
    record = hub.credentials[(account.id, claude.KIND)]["record"]
    assert record["header"]["version"] == 2


def _setup_record(tool: Tool, hub: HubFake, account: User) -> None:
    opened = Account.open(Home.from_env(tool.env))
    try:
        body = {"token": "setup-" + "s" * 30, "email": ADDRESS, "kind": "setup_token"}
        claude.store(opened, body, tool.env, replace=True, given=ADDRESS)
    finally:
        opened.close()


def test_setup_token_record_is_kept_unless_replace(tool: Tool, hub: HubFake, account: User) -> None:
    _setup_record(tool, hub, account)
    tool.claude_keychain(login())
    for command in ("connect", "sync"):
        assert tool.run("claude", command)[1]["reason"] == "setup_token_kept"
    assert stored_body(hub, account)["kind"] == "setup_token"
    assert tool.run("claude", "sync", "--replace")[1]["stored"] is True
    assert stored_body(hub, account)["kind"] == "login_token"


def test_record_of_another_author_is_kept(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    tool.run("claude", "connect")
    record = hub.credentials[(account.id, claude.KIND)]["record"]
    hub.credentials[(account.id, claude.KIND)]["record"] = {**record, "sig": record["sig"][::-1]}
    assert tool.run("claude", "sync")[1]["reason"] == "setup_token_kept"


def test_version_conflict_is_retried_once(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    calls: list[int] = []

    def conflict(body: Any, request: Any) -> tuple[int, Any] | None:
        calls.append(1)
        return (409, {"error": "version_conflict"}) if len(calls) == 1 else None

    hub.hooks[("PUT", "/v1/me/credentials/claude_subscription")] = conflict
    assert tool.run("claude", "connect")[1]["stored"] is True
    assert len(calls) == 2
    hub.hooks[("PUT", "/v1/me/credentials/claude_subscription")] = lambda b, r: (409, {"error": "version_conflict"})
    result = tool.run("claude", "connect", "--replace")[1]
    assert (result["error"], result["hub_error"]) == ("hub_refused", "version_conflict")


def test_other_refusals_are_not_retried(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    hub.hooks[("GET", "/v1/me/credentials/claude_subscription")] = lambda b, r: (403, {"error": "forbidden"})
    assert tool.run("claude", "connect")[1]["hub_error"] == "forbidden"
    hub.hooks[("GET", "/v1/me/credentials/claude_subscription")] = lambda b, r: (200, {"record": "x"})
    assert tool.run("claude", "connect")[1]["reason"] == "response_invalid"


def test_without_a_verified_credential_key(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(cred=False)
    other = hub.add_user()
    pair_user(tool, hub, user)
    # a wrap of the user's scope made by someone else is ignored (only self-wraps count, W1)
    hub.add_wrap(other, WrapSlot(CRED, user.id, 1, user.id), user.identity.kem_public(), b"k" * 32)
    # and one that does not open
    hub.wraps.append({"scope": CRED, "scope_id": user.id, "epoch": "1", "recipient_id": user.id, "wrapped_by": user.id})
    tool.claude_keychain(login())
    result = tool.run("claude", "connect")[1]
    assert (result["error"], result["reason"]) == ("hub_refused", "cred_key_missing")


# --- watch ---


def test_watch_syncs_in_a_loop(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=slept.append))
    tool.claude_keychain(login())
    document = tool.run("claude", "watch", "--interval", "7", "--iterations", "3")[1]
    assert document == {"ok": True, "runs": 3, "stored": 1}
    assert slept == [7, 7]


def test_watch_reports_failures_and_goes_on(
    tool: Tool, account: User, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=lambda seconds: None))
    document = tool.run("claude", "watch", "--iterations", "2")[1]
    assert document == {"ok": True, "runs": 2, "stored": 0}
    assert capsys.readouterr().err.count("claude sync failed: claude_login_missing") == 2


def test_watch_stops_when_revoked(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    hub.revoke(next(iter(hub.agents)))
    assert tool.run("claude", "watch", "--iterations", "2")[1]["error"] == "agent_revoked"


@pytest.mark.parametrize("argv", [["--interval", "0"], ["--iterations", "0"]])
def test_watch_arguments(tool: Tool, argv: list[str]) -> None:
    assert tool.run("claude", "watch", *argv)[1]["error"] == "invalid_argument"


# --- service ---


@pytest.fixture
def loader(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def load(argv: list[str]) -> bool:
        calls.append(argv)
        return True

    monkeypatch.setattr(claude, "run_loader", load)
    return calls


def test_service_install_and_remove(tool: Tool, account: User, loader: list[list[str]]) -> None:
    document = tool.run("claude", "service", "install", "--interval", "120")[1]
    path = Path(document["path"])
    assert document["loaded"] is True
    assert path.parent == tool.root / "services"
    text = path.read_text()
    if sys.platform == "darwin":
        assert "<string>watch</string><string>--interval</string><string>120</string>" in text
        assert loader[0][:2] == ["launchctl", "bootstrap"]
    assert tool.env["AGENT_PLATFORM_HOME"] in text
    removed = tool.run("claude", "service", "remove")[1]
    assert (removed["removed"], removed["unloaded"]) == (True, True)
    assert not path.exists()
    assert tool.run("claude", "service", "remove")[1]["removed"] is False
    assert len(loader) == 2


def test_service_without_loading(tool: Tool, account: User, loader: list[list[str]]) -> None:
    assert tool.run("claude", "service", "install", "--no-load")[1]["loaded"] is False
    assert tool.run("claude", "service", "remove", "--no-load")[1]["unloaded"] is False
    assert loader == []


def test_service_needs_a_pairing(tool: Tool, loader: list[list[str]]) -> None:
    assert tool.run("claude", "service", "install")[1]["error"] == "not_paired"


def test_systemd_unit_and_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    text = claude.service_text({"AGENT_PLATFORM_HOME": "/x y"}, 300, platform="linux")
    assert 'Environment="AGENT_PLATFORM_HOME=/x y"' in text
    assert "ExecStart=" in text
    assert '"watch"' in text
    assert claude.service_path({}, "linux") == tmp_path / ".config" / "systemd" / "user" / claude.SYSTEMD_UNIT
    assert claude.service_path({}, "darwin") == tmp_path / "Library" / "LaunchAgents" / f"{claude.LAUNCHD_LABEL}.plist"
    unit = Path("/u") / claude.SYSTEMD_UNIT
    assert claude.load_command(unit, True, "linux") == ["systemctl", "--user", "enable", "--now", claude.SYSTEMD_UNIT]
    assert claude.load_command(unit, False, "linux")[2] == "disable"
    assert claude.load_command(unit, False, "darwin")[1] == "bootout"
    assert "&amp;" in claude.service_text({"AGENT_PLATFORM_HOME": "a&b"}, 1, platform="darwin")


def test_run_loader(tmp_path: Path) -> None:
    assert claude.run_loader(["true"]) is True
    assert claude.run_loader([str(tmp_path / "missing")]) is False


# --- the account behind the login (HOT-39, ADR-081 section 8) ---

ACCOUNT = "9e8d7c6b-0000-4000-8000-0000000000a1"
OTHER_ACCOUNT = "9e8d7c6b-0000-4000-8000-0000000000b2"
REF = accounts.account_ref(ACCOUNT)
OTHER_REF = accounts.account_ref(OTHER_ACCOUNT)
DEFAULT_CLIENT = claude.profile_client  # taken before the fixture `profile` replaces it


def _names(account_id: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(200, json={"account": {"uuid": account_id, "email": "x@example.com"}})


def _puts(hub: HubFake) -> list[int]:
    calls: list[int] = []

    def count(body: Any, request: Any) -> None:
        calls.append(1)

    hub.hooks[("PUT", "/v1/me/credentials/claude_subscription")] = count
    return calls


def test_the_login_is_stored_with_its_account(tool: Tool, hub: HubFake, account: User, profile: Profile) -> None:
    tool.claude_file(login())
    profile.answer = _names(ACCOUNT)
    document = tool.run("claude", "connect")[1]
    assert document["stored"] is True
    assert hub.account_refs[(account.id, claude.KIND)] == REF
    [request] = profile.requests
    assert str(request.url) == claude.PROFILE_URL
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["anthropic-beta"] == "oauth-2025-04-20"
    # an unchanged token is neither read again nor written
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert len(profile.requests) == 1
    # the endpoint may be configured; a token it refuses is stored without an account
    profile.answer = lambda request: httpx.Response(401, json={})
    tool.claude_file(login(token=TOKEN + "b"))
    env = {claude.PROFILE_ENV: "https://profile.example.test/api/oauth/profile"}
    assert tool.run("claude", "sync", env=env)[1]["stored"] is True
    assert str(profile.requests[-1].url) == env[claude.PROFILE_ENV]
    assert hub.account_refs[(account.id, claude.KIND)] is None
    no_canary_anywhere(tool, hub, document)


def test_an_organization_subscription_is_refused_and_nothing_is_stored(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    tool.claude_file(login())
    profile.answer = _names(ACCOUNT)
    hub.org_accounts.add(REF)
    for command in ("connect", "sync"):
        code, result = tool.run("claude", command)
        assert (code, result["error"]) == (1, "subscription_duplicate_account")
        assert set(result) == {"ok", "error", "next"}
        assert "already a subscription of one of your organizations" in result["next"]
    assert (account.id, claude.KIND) not in hub.credentials
    # another account is stored as before
    profile.answer = _names(OTHER_ACCOUNT)
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert hub.account_refs[(account.id, claude.KIND)] == OTHER_REF


@pytest.mark.parametrize(
    "answer",
    [
        lambda request: httpx.Response(500, json={}),
        lambda request: httpx.Response(200, json={"account": {}}),
        lambda request: httpx.Response(200, content=b"<html>"),
    ],
)
def test_an_unreadable_profile_stores_nothing(
    tool: Tool, hub: HubFake, account: User, profile: Profile, answer: Callable[[httpx.Request], httpx.Response]
) -> None:
    tool.claude_file(login())
    profile.answer = answer
    code, result = tool.run("claude", "sync")
    assert (code, result["error"]) == (1, "claude_account_unreadable")
    assert (account.id, claude.KIND) not in hub.credentials


def test_a_transport_error_of_the_profile_stores_nothing(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    tool.claude_file(login())
    profile.answer = down
    assert tool.run("claude", "connect")[1]["error"] == "claude_account_unreadable"
    assert (account.id, claude.KIND) not in hub.credentials


def test_a_setup_token_copy_of_an_organization_account_is_not_refused(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """Accepted residual risk (ADR-081 section 8): a setup token has no profile scope, so the profile endpoint refuses
    it and its account is never named; even when the account is an organization's subscription the copy is stored
    without a reference, and the hub cannot refuse it."""
    hub.org_accounts.add(REF)
    profile.answer = lambda request: httpx.Response(403, json={"error": {"type": "permission_error"}})
    opened = Account.open(Home.from_env(tool.env))
    try:
        body = {"token": "setup-" + "s" * 30, "email": ADDRESS, "kind": "setup_token"}
        result = claude.store(opened, body, tool.env, replace=True, given=ADDRESS)
    finally:
        opened.close()
    assert result["stored"] is True
    assert len(profile.requests) == 1
    assert hub.account_refs[(account.id, claude.KIND)] is None
    assert stored_body(hub, account)["kind"] == "setup_token"


def test_the_default_profile_client() -> None:
    with DEFAULT_CLIENT() as client:
        assert client.timeout.read == reader.TIMEOUT_S
        assert client.follow_redirects is False
        assert client.trust_env is False


def test_watch_reports_a_duplicate_once_and_sends_it_no_more(
    tool: Tool,
    hub: HubFake,
    account: User,
    *,
    profile: Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rounds: list[Callable[[], None]] = []

    def sleep(seconds: float) -> None:
        if rounds:
            rounds.pop(0)()

    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=sleep))
    tool.claude_file(login())
    profile.answer = _names(ACCOUNT)
    hub.org_accounts.add(REF)
    puts = _puts(hub)

    def renew() -> None:
        tool.claude_file(login(token=TOKEN + "r"))

    # round 2: the same token; round 3: Claude Code renewed the token of the same account
    rounds.append(lambda: None)
    rounds.append(renew)
    document = tool.run("claude", "watch", "--iterations", "3")[1]
    assert document == {"ok": True, "runs": 3, "stored": 0, "duplicate": True}
    assert len(profile.requests) == 2  # round 1 and the renewed token; never the same token twice
    assert len(puts) == 1  # only round 1 asked the hub
    err = capsys.readouterr().err
    assert err.count("claude sync stopped (subscription_duplicate_account)") == 1
    assert "claude sync failed" not in err
    # Claude Code is signed in with another account: stored again
    tool.claude_file(login(token=TOKEN + "o"))
    profile.answer = _names(OTHER_ACCOUNT)
    document = tool.run("claude", "watch", "--iterations", "2")[1]
    assert document == {"ok": True, "runs": 2, "stored": 1}
    assert hub.account_refs[(account.id, claude.KIND)] == OTHER_REF


def test_watch_asks_again_after_a_while(
    tool: Tool,
    hub: HubFake,
    account: User,
    *,
    profile: Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The organization may have logged the subscription out since the refusal: the hub is asked once per `ASK_AGAIN_S`,
    and a refusal of the same account is not reported again."""
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 4:  # before round 5
            hub.org_accounts.clear()

    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=sleep))
    tool.claude_file(login())
    profile.answer = _names(ACCOUNT)
    hub.org_accounts.add(REF)
    puts = _puts(hub)
    watch = ("claude", "watch", "--interval", str(claude.ASK_AGAIN_S // 2), "--iterations")
    assert tool.run(*watch, "4")[1] == {"ok": True, "runs": 4, "stored": 0, "duplicate": True}
    assert len(puts) == 2  # rounds 1 and 3
    assert capsys.readouterr().err.count("claude sync stopped (subscription_duplicate_account)") == 1
    slept.clear()
    assert tool.run(*watch, "5")[1] == {"ok": True, "runs": 5, "stored": 1}
    assert len(puts) == 5  # rounds 1, 3 and 5, the last one stored
    assert hub.account_refs[(account.id, claude.KIND)] == REF


def test_service_install_refuses_an_organization_subscription(
    tool: Tool, hub: HubFake, account: User, profile: Profile, loader: list[list[str]]
) -> None:
    tool.claude_file(login())
    profile.answer = _names(ACCOUNT)
    hub.org_accounts.add(REF)
    code, result = tool.run("claude", "service", "install")
    assert (code, result["error"]) == (1, "subscription_duplicate_account")
    assert loader == []
    assert not claude.service_path(tool.env).exists()
    # another account: synced once, then installed
    profile.answer = _names(OTHER_ACCOUNT)
    assert tool.run("claude", "service", "install")[1]["loaded"] is True
    assert hub.account_refs[(account.id, claude.KIND)] == OTHER_REF


# --- the address of the account (owner's order of 2026-12-15) ---

ADDRESS = "ada@example.com"
LOCAL_ADDRESS = "local@example.com"


def _local(tool: Tool, document: object) -> Path:
    """The account file of the local Claude Code login (`.claude.json` beside the credentials file)."""
    path = Path(tool.env["CLAUDE_CONFIG_DIR"]) / claude.ACCOUNT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(document, bytes):
        path.write_bytes(document)
    else:
        path.write_text(document if isinstance(document, str) else json.dumps(document))
    return path


def _oauth_account(email: object = LOCAL_ADDRESS, uuid: object = ACCOUNT) -> dict[str, Any]:
    return {"numStartups": 3, "oauthAccount": {"emailAddress": email, "accountUuid": uuid, "organizationName": "x"}}


def _profile_of(account_id: str, email: object = ADDRESS) -> Callable[[httpx.Request], httpx.Response]:
    account_doc: dict[str, object] = {"uuid": account_id}
    if email is not None:
        account_doc["email"] = email
    return lambda request: httpx.Response(200, json={"account": account_doc, "organization": {"uuid": OTHER_ACCOUNT}})


def test_connect_stores_the_address_the_profile_names(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    tool.claude_file(login())
    _local(tool, _oauth_account())
    profile.answer = _profile_of(ACCOUNT)
    document = tool.run("claude", "connect")[1]
    assert (document["stored"], document["email"]) == (True, ADDRESS)
    assert stored_body(hub, account)["email"] == ADDRESS
    # `credentials list` shows it, never the token
    listed = tool.run("credentials", "list")[1]
    row = next(item for item in listed["credentials"] if item["kind"] == claude.KIND)
    assert (row["email"], row["origin"]) == (ADDRESS, "login_token")
    assert TOKEN not in json.dumps(listed)
    # the next sync of the same token names the stored address and writes nothing
    assert tool.run("claude", "sync")[1] | {"expires_at": None} == {
        "ok": True,
        "stored": False,
        "reason": "unchanged",
        "kind": "login_token",
        "expires_at": None,
        "email": ADDRESS,
        **_told(_first_id(hub, account)),
    }
    assert len(profile.requests) == 1
    no_canary_anywhere(tool, hub, document, listed)


def test_a_refused_profile_takes_the_address_of_the_local_login(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    tool.claude_keychain(login())
    _local(tool, _oauth_account())
    profile.answer = _refuses
    document = tool.run("claude", "connect")[1]
    assert document["email"] == LOCAL_ADDRESS
    assert stored_body(hub, account)["email"] == LOCAL_ADDRESS
    assert hub.account_refs[(account.id, claude.KIND)] is None


def test_the_local_address_only_for_the_account_the_profile_names(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    tool.claude_file(login())
    profile.answer = _profile_of(ACCOUNT, email=None)
    _local(tool, _oauth_account(uuid=ACCOUNT.upper()))  # the same account, in upper case
    assert tool.run("claude", "connect")[1]["email"] == LOCAL_ADDRESS
    # a local login of another account names no address for this token: nothing is stored (ADR-1892 section 6e)
    _local(tool, _oauth_account(uuid=OTHER_ACCOUNT))
    tool.claude_file(login(token=TOKEN + "b"))
    code, refused = tool.run("claude", "sync")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "login_unnamed")
    # a malformed address of the profile is no address
    profile.answer = _profile_of(ACCOUNT, email="not an address")
    _local(tool, {"other": 1})
    tool.claude_file(login(token=TOKEN + "c"))
    assert tool.run("claude", "sync")[1]["reason"] == "login_unnamed"
    assert (stored_body(hub, account)["token"], stored_body(hub, account)["email"]) == (TOKEN, LOCAL_ADDRESS)


def test_a_login_nobody_names_is_never_stored(
    tool: Tool, hub: HubFake, account: User, profile: Profile, local_login: Path
) -> None:
    """ADR-1892 section 6e: neither the provider nor the local login names the address, so nothing is sent."""
    local_login.unlink()
    profile.answer = _refuses
    tool.claude_file(login())
    for command in ("connect", "sync"):
        code, refused = tool.run("claude", command)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "login_unnamed")
        assert "Nothing was stored" in refused["next"]
    assert (account.id, claude.KIND) not in hub.credentials


def _record_from_before(hub: HubFake, account: User) -> None:
    """The record as `claude connect` stored it before 2026-12-15: it names no address."""
    seal(hub, account, claude.KIND, claude.login_body(TOKEN, int(time.time() * 1000) + 3_600_000))
    assert stored_body(hub, account)["email"] is None


def test_a_record_without_an_address_gets_it_on_the_next_sync(
    tool: Tool, hub: HubFake, account: User, *, profile: Profile, local_login: Path
) -> None:
    """Records stored before this fix carry no address: the next sync of the same token fills it, once."""
    local_login.unlink()
    tool.claude_file(login())
    profile.answer = _profile_of(ACCOUNT)
    _record_from_before(hub, account)
    # no address known locally: the same token is not written again (no write in every round)
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert profile.requests == []
    _local(tool, _oauth_account())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["version"], document["email"]) == (True, 2, ADDRESS)
    assert stored_body(hub, account)["email"] == ADDRESS
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert hub.credentials[(account.id, claude.KIND)]["record"]["header"]["version"] == 2


def test_the_same_token_is_not_written_again_without_an_address(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """The local login names an address, but the profile names another account without one: no address can be
    stored, so the same token is not written again in every round."""
    tool.claude_file(login())
    profile.answer = _profile_of(OTHER_ACCOUNT, email=None)
    _record_from_before(hub, account)
    for _ in range(2):
        assert tool.run("claude", "sync")[1] | {"expires_at": None} == {
            "ok": True,
            "stored": False,
            "reason": "unchanged",
            "kind": "login_token",
            "expires_at": None,
            "email": None,
            **_told(_first_id(hub, account)),
        }
    assert hub.credentials[(account.id, claude.KIND)]["record"]["header"]["version"] == 1
    # a new token of that account is refused: no record is written without an address
    tool.claude_file(login(token=TOKEN + "n"))
    assert tool.run("claude", "sync")[1]["reason"] == "login_unnamed"
    assert stored_body(hub, account)["token"] == TOKEN


def test_a_refused_profile_does_not_refill_and_keeps_the_account(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """A record stored with its account but without an address is not written again while the profile refuses the
    unchanged token: the write would carry no `account_ref` and drop the hub's naming of the account (HOT-39)."""
    tool.claude_file(login())
    _record_from_before(hub, account)
    hub.account_refs[(account.id, claude.KIND)] = REF
    profile.answer = lambda request: httpx.Response(401, json={})
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert hub.credentials[(account.id, claude.KIND)]["record"]["header"]["version"] == 1
    assert hub.account_refs[(account.id, claude.KIND)] == REF
    # the account alone does not prove the address of the local file, for no command
    profile.answer = _profile_of(ACCOUNT, email=None)
    for command in ("sync", "connect"):
        document = tool.run("claude", command)[1]
        assert (document["stored"], document.get("reason"), document["email"]) == (False, "unchanged", None)
    assert hub.credentials[(account.id, claude.KIND)]["record"]["header"]["version"] == 1
    # once the profile names the address as well, it is filled
    profile.answer = _profile_of(ACCOUNT)
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["email"]) == (True, ADDRESS)
    assert hub.account_refs[(account.id, claude.KIND)] == REF


def test_a_kept_setup_token_names_its_address(tool: Tool, hub: HubFake, account: User) -> None:
    _setup_record(tool, hub, account)
    tool.claude_keychain(login())
    _local(tool, _oauth_account())
    assert tool.run("claude", "sync")[1] | {"expires_at": None} == {
        "ok": True,
        "stored": False,
        "reason": "setup_token_kept",
        "kind": "login_token",
        "expires_at": None,
        "email": ADDRESS,
        **_told(_first_id(hub, account)),
    }


# --- the login whose record is no primary one any more (ADR-1882, amendment of 2026-12-28) ---

CHOSEN: dict[str, Any] = {
    "name": "Team",
    "note": "for the team",
    "use": {"pool": False, "orgs": ["01930001-0000-7000-8000-0000000000aa"]},
    "mailbox": {
        "imap_host": "imap.example.com",
        "imap_port": 993,
        "imap_user": "u",
        "imap_password": "p",
        "email": "u@example.com",
    },
}
"""What the owner set on the record."""


def _own(hub: HubFake, account: User, **fields: object) -> str:
    """An own record that is not the primary one, as the hub keeps it once its owner chose whom it serves."""
    body = {"token": TOKEN, "email": LOCAL_ADDRESS, "kind": "login_token", **CHOSEN, **fields}
    return add(hub, account.id, sealed(hub, account, {key: value for key, value in body.items() if value is not None}))


@pytest.mark.parametrize("command", ["sync", "connect"])
def test_a_login_without_a_primary_record_goes_into_the_own_record_that_holds_it(
    tool: Tool, hub: HubFake, account: User, command: str
) -> None:
    other = _own(hub, account, email="other@example.com", token="other-" + "o" * 30)
    held = _own(hub, account, email=LOCAL_ADDRESS.upper())
    read = state_of(hub).records[held]["record"]["sig"]
    tool.claude_keychain(login(token=TOKEN + "b"))
    document = tool.run("claude", command)[1]
    assert (document["stored"], document["version"], document["email"]) == (True, 2, LOCAL_ADDRESS.upper())
    assert document | _told(held, CHOSEN["use"]) == document
    [put] = state_of(hub).puts
    assert put["expected_sig"] == read
    assert not {"address", "addresses"} & set(put)  # the account stays, and with it the stored addresses
    body = stored(hub, account, held)
    assert (body["token"], body["kind"], body["email"]) == (TOKEN + "b", "login_token", LOCAL_ADDRESS.upper())
    assert {name: body[name] for name in CHOSEN} == CHOSEN
    assert "expires_at" in body
    assert state_of(hub).records[other]["record"]["header"]["version"] == 1
    assert (account.id, claude.KIND) not in hub.credentials
    no_canary_anywhere(tool, hub, document)


def test_the_same_token_is_not_written_into_the_own_record_again(tool: Tool, hub: HubFake, account: User) -> None:
    held = _own(hub, account, use=None)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"], document["email"]) == (False, "unchanged", LOCAL_ADDRESS)
    assert document | _told(held, {"pool": False, "orgs": []}) == document  # only measured: it serves no session
    assert state_of(hub).records[held]["record"]["header"]["version"] == 1
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize("command", [("connect",), ("sync",), ("watch", "--iterations", "1")])
def test_a_login_seals_no_use_into_a_named_record_without_one(
    tool: Tool, hub: HubFake, account: User, command: tuple[str, ...], primary: bool
) -> None:
    """A sealed nobody would be a choice of the owner, which a move to an organization keeps: the record stays without a
    use, whether it is the primary one or a further one."""
    before = {"token": "before-" + "b" * 30, "email": LOCAL_ADDRESS, "kind": "login_token", "name": "Seat"}
    held = None if primary else add(hub, account.id, sealed(hub, account, before))
    if primary:
        seal(hub, account, claude.KIND, before)
    tool.claude_keychain(login())
    code, document = tool.run("claude", *command)
    assert code == 0, document
    body = stored_body(hub, account) if held is None else stored(hub, account, held)
    assert (body["token"], body["name"], "use" in body) == (TOKEN, "Seat", False)


def _unlisted(hub: HubFake, account: User, **fields: object) -> str:
    """An own record the hub leaves out of the list, before its first measurement or of an account nobody names: only
    `own_addresses` names it."""
    held = _own(hub, account, **fields)
    entry = {"id": held, "kind": claude.KIND, "version": 1, "address": None, "owner_due": True}
    state_of(hub).own_addresses = [{**entry, "sealed": [], "due": []}]
    state_of(hub).unlisted.add(held)
    return held


def test_a_login_goes_into_the_own_record_the_hub_does_not_list(tool: Tool, hub: HubFake, account: User) -> None:
    held = _unlisted(hub, account)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["reason"], document["subscription_id"]) == ("unchanged", held)
    tool.claude_keychain(login(token=TOKEN + "b"))
    document = tool.run("claude", "connect")[1]
    assert (document["stored"], document["version"], document["subscription_id"]) == (True, 2, held), document
    assert stored(hub, account, held)["token"] == TOKEN + "b"
    assert (account.id, claude.KIND) not in hub.credentials


def test_sync_waits_for_the_account_of_an_own_record_the_hub_does_not_list(
    tool: Tool, hub: HubFake, account: User
) -> None:
    held = _unlisted(hub, account)
    body = {"token": "other-" + "o" * 30, "email": None, "kind": "setup_token"}
    state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"]) == (False, claude.OWN_UNREADABLE)
    assert (account.id, claude.KIND) not in hub.credentials


def test_watch_reports_an_own_record_of_an_unknown_account_once(  # noqa: PLR0917
    tool: Tool,
    hub: HubFake,
    account: User,
    profile: Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The login waits without a request to the provider in every round: one per token and `ASK_AGAIN_S`."""
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=lambda seconds: None))
    held = _own(hub, account)
    body = {"token": "other-" + "o" * 30, "email": None, "kind": "setup_token"}
    state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    tool.claude_keychain(login())
    assert tool.run("claude", "watch", "--iterations", "3")[1] == {"ok": True, "runs": 3, "stored": 0}
    assert len(profile.requests) == 1
    assert capsys.readouterr().err.count("claude sync waits (own_unreadable)") == 1
    half = str(claude.ASK_AGAIN_S // 2)
    assert tool.run("claude", "watch", "--interval", half, "--iterations", "4")[1]["stored"] == 0
    assert len(profile.requests) == 3  # rounds 1 and 3
    assert capsys.readouterr().err.count("claude sync waits (own_unreadable)") == 1
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("command", ["sync", "connect"])
def test_the_local_address_of_another_account_keeps_no_login_out(
    tool: Tool, hub: HubFake, account: User, profile: Profile, command: str
) -> None:
    """The local file names the account of an own setup token, the provider another one for the token: the login is no
    copy of that record and is stored."""
    held = _own(hub, account, kind="setup_token", token="kept-" + "k" * 30)
    profile.answer = _profile_of(OTHER_ACCOUNT)
    tool.claude_keychain(login())
    document = tool.run("claude", command)[1]
    assert (document["stored"], document["email"]) == (True, ADDRESS), document
    assert stored_body(hub, account)["token"] == TOKEN
    assert state_of(hub).records[held]["record"]["header"]["version"] == 1


@pytest.mark.parametrize(("kind", "refresh"), [("setup_token", None), ("oauth_login", "kept-refresh")])
def test_an_own_record_of_another_login_is_kept_unless_replace(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, profile: Profile, kind: str, refresh: str | None
) -> None:
    held = _own(hub, account, kind=kind, token="kept-" + "k" * 30, refresh_token=refresh)
    tool.claude_keychain(login())
    for command in ("connect", "sync"):
        document = tool.run("claude", command)[1]
        assert (document["stored"], document["reason"], document["email"]) == (
            False,
            "setup_token_kept",
            LOCAL_ADDRESS,
        )
        assert document | _told(held, CHOSEN["use"]) == document
        assert "replaced" not in document  # nothing was
    assert len(profile.requests) == 2  # the address is compared once the provider was asked, by each command
    assert stored(hub, account, held)["kind"] == kind
    document = tool.run("claude", "sync", "--replace")[1]
    assert (document["stored"], document.get("replaced")) == (True, None if refresh is None else "oauth_login")
    body = stored(hub, account, held)
    assert (body["kind"], body["token"], body["use"]) == ("login_token", TOKEN, CHOSEN["use"])
    assert "refresh_token" not in body
    assert (account.id, claude.KIND) not in hub.credentials


def _meanwhile(monkeypatch: pytest.MonkeyPatch, write: Callable[[], None]) -> list[int]:
    """`write` runs after the tool compared the own records and before it writes; one entry per comparison."""
    compared: list[int] = []
    read = claude.read_profile

    def reading(environ: Any, token: str) -> claude.Named | None:
        compared.append(len(compared) + 1)
        write()
        return read(environ, token)

    monkeypatch.setattr(claude, "read_profile", reading)
    return compared


def test_an_own_record_of_another_account_by_now_is_not_written_over(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleted and created again under its ID, the record has the version that was read and holds another account."""
    held = _own(hub, account)
    other = {"token": "other-" + "o" * 30, "email": "other@example.com", "kind": "login_token"}
    again = sealed(hub, account, other, record_id=held)

    def write() -> None:
        state_of(hub).records[held]["record"] = again

    compared = _meanwhile(monkeypatch, write)
    tool.claude_keychain(login(token=TOKEN + "b"))
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert len(compared) == 2
    assert (state_of(hub).records[held]["record"], state_of(hub).puts) == (again, [])
    assert stored_body(hub, account)["token"] == TOKEN + "b"


def test_an_own_record_removed_meanwhile_is_compared_again(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _own(hub, account)

    def write() -> None:
        state_of(hub).records.pop(held, None)

    compared = _meanwhile(monkeypatch, write)
    tool.claude_keychain(login(token=TOKEN + "b"))
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert len(compared) == 2
    assert held not in state_of(hub).records
    assert stored_body(hub, account)["token"] == TOKEN + "b"


def test_a_primary_record_stored_meanwhile_is_not_written_over(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first comparison found no primary record: one that is there at the next was never the one this login was
    meant for, so nothing is written over it (`credentials.ReadFirst`, shared by the comparisons)."""
    held = _own(hub, account)
    other = {"token": "other-" + "o" * 30, "email": "other@example.com", "kind": "login_token"}

    def write() -> None:
        if state_of(hub).records.pop(held, None) is not None:
            seal(hub, account, claude.KIND, other)

    _meanwhile(monkeypatch, write)
    tool.claude_keychain(login(token=TOKEN + "b"))
    code, document = tool.run("claude", "sync")
    assert (code, document["error"], document["hub_error"]) == (1, "hub_refused", "version_conflict")
    assert stored_body(hub, account) == other


def test_an_own_record_that_keeps_changing_ends_with_the_conflict(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _own(hub, account)
    versions = iter(range(2, 10))

    def write() -> None:
        body = {"token": TOKEN, "email": LOCAL_ADDRESS, "kind": "login_token"}
        renewed = sealed(hub, account, body, record_id=held, version=next(versions))
        state_of(hub).records[held]["record"] = renewed

    compared = _meanwhile(monkeypatch, write)
    tool.claude_keychain(login(token=TOKEN + "b"))
    code, document = tool.run("claude", "sync")
    assert (code, document["error"], document["hub_error"]) == (1, "hub_refused", "version_conflict")
    assert len(compared) == ownlogins.COMPARISONS
    assert state_of(hub).puts == []
    assert (account.id, claude.KIND) not in hub.credentials


def test_a_login_no_own_record_holds_is_stored_as_a_new_one(tool: Tool, hub: HubFake, account: User) -> None:
    held = _own(hub, account, email="other@example.com", token="other-" + "o" * 30)
    tool.claude_keychain(login())
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert stored_body(hub, account)["token"] == TOKEN
    assert state_of(hub).records[held]["record"]["header"]["version"] == 1


@pytest.mark.parametrize("command", ["sync", "connect"])
def test_an_own_record_without_an_address_gets_it_sealed_with_the_login_that_names_it(
    tool: Tool, hub: HubFake, account: User, profile: Profile, command: str
) -> None:
    """No subscription is stored without its address (ADR-1892 section 6e): the write of the login that names it brings
    it sealed for the user and for every organization of the user, and nothing is stored beside the record before."""
    acme = team(tool, "Acme")
    held = _own(hub, account, use={"pool": False, "orgs": [acme]})
    body = {**stored(hub, account, held), "email": None}
    record = state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    tool.claude_keychain(login())
    # `sync` writes the unchanged token only once the provider names its account
    profile.answer = _refuses
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert (state_of(hub).puts, state_of(hub).address_puts) == ([], [])
    profile.answer = _profile_of(ACCOUNT)
    document = tool.run("claude", command)[1]
    assert (document["stored"], document["version"], document["email"]) == (True, 2, ADDRESS)
    assert stored(hub, account, held)["email"] == ADDRESS
    [put] = state_of(hub).puts
    assert (put["expected_version"], put["expected_sig"]) == (1, record["sig"])
    assert _own_address(account, held, put) == ADDRESS
    opened = dict(_opened_for(tool, held, item) for item in put["addresses"])
    assert acme in opened  # beside the person's own organization
    assert opened == {org.id: ADDRESS for org in hub.orgs.values() if org.log.state.member(account.id) is not None}
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert (len(state_of(hub).puts), state_of(hub).address_puts) == (1, [])
    assert (account.id, claude.KIND) not in hub.credentials


def _own_address(account: User, held: str, put: dict[str, Any]) -> str:
    """The address a write of the record `held` brings for its owner."""
    epoch, blob = put["address"]["epoch"], put["address"]["sealed"]
    key = account.cred_keys[epoch]
    return open_owner_address(key, owner_id=account.id, epoch=epoch, record_id=held, sealed=blob)


KEPT_ADDRESS = "kept@example.com"
"""The address the hub keeps beside an own record whose body names none."""


@pytest.mark.parametrize("refused", [False, True])
def test_an_unverified_local_address_never_replaces_the_one_the_hub_keeps(
    tool: Tool, hub: HubFake, account: User, profile: Profile, refused: bool
) -> None:
    """Review 2 of #4243, finding 1: the provider refuses the profile, so the local address may be another account's.
    Before the login is stored only the missing addresses are added, with the address the hub keeps, and a refused login
    leaves every stored one as it was."""
    profile.answer = _refuses
    acme = team(tool, "Acme")
    held = _own(hub, account)
    body = {**stored(hub, account, held), "email": None}
    record = state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    _keeps(hub, account, held, KEPT_ADDRESS, stored_for=acme)
    state_of(hub).refuse_put = refused
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    [missing] = state_of(hub).address_puts
    assert (missing["version"], missing["sig"], "address" in missing) == (1, record["sig"], False)
    opened = dict(_opened_for(tool, held, item) for item in missing["addresses"])
    member = {org.id for org in hub.orgs.values() if org.log.state.member(account.id) is not None}
    assert (opened, acme in member) == (dict.fromkeys(member - {acme}, KEPT_ADDRESS), True)
    [put] = state_of(hub).puts
    assert not {"address", "addresses"} & set(put)  # the hub keeps every stored address
    if refused:
        assert (code, document["hub_error"]) == (1, "forbidden")
        assert state_of(hub).records[held]["record"] == record
    else:
        assert (document["stored"], document["version"], document["email"]) == (True, 2, KEPT_ADDRESS), document
        assert stored(hub, account, held)["email"] == KEPT_ADDRESS
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("refused", [False, True])
def test_a_verified_other_address_goes_only_with_the_login_that_brings_it(
    tool: Tool, hub: HubFake, account: User, profile: Profile, refused: bool
) -> None:
    """Review 2 of #4243, finding 1: the stored address is replaced by the write of the login itself or not at all."""
    held = _own(hub, account)
    body = {**stored(hub, account, held), "email": None}
    record = state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    _keeps(hub, account, held, KEPT_ADDRESS)
    state_of(hub).refuse_put = refused
    profile.answer = _profile_of(ACCOUNT)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    [put] = state_of(hub).puts
    assert (state_of(hub).address_puts, _own_address(account, held, put)) == ([], ADDRESS)
    if refused:
        assert (code, document["hub_error"]) == (1, "forbidden")
        assert state_of(hub).records[held]["record"] == record
    else:
        assert (document["stored"], document["version"], document["email"]) == (True, 2, ADDRESS), document
        assert stored(hub, account, held)["email"] == ADDRESS


def test_an_unchanged_login_whose_address_cannot_be_verified_names_its_record(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """Review 2 of #4243, finding 5: the answer names the record that holds the login, whom it serves and the command
    that changes that, as every other answer about it."""
    profile.answer = _refuses
    held = _own(hub, account)
    body = {**stored(hub, account, held), "email": None}
    state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    _keeps(hub, account, held, KEPT_ADDRESS)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"], document["email"]) == (False, "unchanged", KEPT_ADDRESS)
    assert document | _told(held, CHOSEN["use"]) == document
    assert (state_of(hub).puts, state_of(hub).address_puts) == ([], [])
    assert (account.id, claude.KIND) not in hub.credentials


MANY = [f"01930001-0000-7000-8000-{index:012x}" for index in range(1, subaddresses.MAX_WRITE + 2)]
"""The organizations of a user who is a member of one more than a single request names."""


@pytest.fixture
def many_orgs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The user is a member of `MANY` and holds the member key of each."""
    monkeypatch.setattr(subaddresses, "own_orgs", lambda _account: list(MANY))
    monkeypatch.setattr(subaddresses, "_epoch", lambda _account, _org: 1)
    monkeypatch.setattr(subaddresses.Opener, "key", lambda _opener, _org, _epoch: bytes(range(32)))
    return MANY


def _nameless(hub: HubFake, account: User) -> str:
    """An own record of the local login's token that names no address, stored sealed for the last of `MANY` before."""
    held = _own(hub, account)
    body = {**stored(hub, account, held), "email": None}
    state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    state_of(hub).sealed[held] = {MANY[-1]}
    return held


def test_an_address_reaches_every_organization_beyond_one_request(
    tool: Tool, hub: HubFake, account: User, profile: Profile, many_orgs: list[str]
) -> None:
    held = _nameless(hub, account)
    profile.answer = _profile_of(ACCOUNT)
    tool.claude_keychain(login())
    document = tool.run("claude", "connect")[1]
    assert (document["stored"], document["version"], document["email"]) == (True, 2, ADDRESS), document
    assert state_of(hub).sealed[held] == set(many_orgs)
    [put], [rest] = state_of(hub).puts, state_of(hub).address_puts
    assert (len(put["addresses"]), "address" in put) == (subaddresses.MAX_WRITE, True)
    assert (len(rest["addresses"]), "address" in rest) == (1, False)


def test_an_organization_that_misses_the_address_of_a_stored_login_is_named(
    tool: Tool, hub: HubFake, account: User, profile: Profile, many_orgs: list[str]
) -> None:
    held = _nameless(hub, account)
    state_of(hub).refuse_addresses = 1
    profile.answer = _profile_of(ACCOUNT)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    assert (code, document["error"], document["reason"]) == (1, "hub_refused", "addresses_incomplete")
    assert document["addresses_incomplete"] == _due(held, "forbidden", many_orgs[subaddresses.MAX_WRITE :])
    assert document | _said(held, ADDRESS, version=2, use=CHOSEN["use"]) == document
    assert stored(hub, account, held)["email"] == ADDRESS


def _due(record_id: str, cause: str, orgs: list[str]) -> list[dict[str, Any]]:
    """`addresses_incomplete` of a login whose address did not reach `orgs`."""
    return [{"id": record_id, "orgs": orgs, "cause": cause}]


def _said(record_id: str, email: str, *, version: int, use: object, kind: str = "login_token") -> dict[str, Any]:
    """What the refusal says of the stored login all the same, as a successful answer does."""
    return {
        "stored": True,
        "subscription_id": record_id,
        "version": version,
        "email": email,
        "use": use,
        "kind": kind,
    }


def test_watch_counts_a_login_whose_address_is_still_due_as_stored(
    tool: Tool, hub: HubFake, account: User, many_orgs: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Hint of Review 1 of #4258: the login is stored, so the service neither counts it as failed nor says so."""
    state_of(hub).refuse_addresses = 1
    tool.claude_keychain(login())
    capsys.readouterr()
    assert tool.run("claude", "watch", "--iterations", "1")[1] == {"ok": True, "runs": 1, "stored": 1}
    said = capsys.readouterr().err
    assert "claude sync stored the login; only its address is still due for 1 of your organizations (forbidden)" in said
    assert ("claude sync failed" in said, "agent-platform subscriptions addresses" in said) == (False, True)
    assert (stored_body(hub, account)["token"], len(many_orgs)) == (TOKEN, subaddresses.MAX_WRITE + 1)


@pytest.mark.parametrize("command", ["sync", "setup-token"])
def test_a_stored_primary_login_whose_address_is_still_due_names_its_result(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, many_orgs: list[str], command: str
) -> None:
    async def token(*_args: object) -> str:
        return "new-" + "n" * 30

    monkeypatch.setattr(claude, "claude_program", lambda _environ: "claude")
    monkeypatch.setattr(claude, "_run_setup_token", token)
    state_of(hub).refuse_addresses = 1
    tool.claude_keychain(login())
    named = ("--email", LOCAL_ADDRESS) if command == "setup-token" else ()
    code, document = tool.run("claude", command, *named)
    assert (code, document["reason"]) == (1, "addresses_incomplete")
    held, kind = _first_id(hub, account), "login_token" if command == "sync" else "setup_token"
    assert document["addresses_incomplete"] == _due(held, "forbidden", many_orgs[subaddresses.MAX_WRITE :])
    assert document | _said(held, LOCAL_ADDRESS, version=1, use="own_sessions", kind=kind) == document


def test_a_record_renamed_before_its_remaining_addresses_names_what_is_due(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, profile: Profile, many_orgs: list[str]
) -> None:
    """Review 2 of #4243, finding 3: a rename between the write of the login and the remaining addresses advances the
    signature, so the hub refuses them; what the hub names due of the renamed record is reported, never taken for
    done."""
    held, missing = _nameless(hub, account), many_orgs[subaddresses.MAX_WRITE :]
    write = subaddresses._put

    def renamed(*args: Any) -> Any:
        body = {**stored(hub, account, held), "name": "Renamed"}
        state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held, version=3)
        entry = {"id": held, "kind": claude.KIND, "version": 3, "sealed": [], "due": missing}
        state_of(hub).own_addresses = [{**entry, "address": None, "owner_due": False}]
        return write(*args)

    monkeypatch.setattr(subaddresses, "_put", renamed)
    profile.answer = _profile_of(ACCOUNT)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    assert (code, document["reason"]) == (1, "addresses_incomplete")
    assert document["addresses_incomplete"] == _due(held, "version_conflict", missing)
    assert not set(missing) & state_of(hub).sealed[held]


@pytest.mark.parametrize("refused", [False, True])
def test_the_primary_record_reaches_every_organization_beyond_one_request(
    tool: Tool, hub: HubFake, account: User, many_orgs: list[str], refused: bool
) -> None:
    """The write by the kind brings the address and ends the ones stored before; the organizations it cannot name
    follow, bound to the record just written."""
    state_of(hub).refuse_addresses = 1 if refused else 0
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    record = hub.credentials[(account.id, claude.KIND)]["record"]
    assert len(state_of(hub).kind_puts[-1]["addresses"]) == subaddresses.MAX_WRITE
    [rest] = state_of(hub).address_puts
    assert (rest["version"], rest["sig"], "address" in rest) == (1, record["sig"], False)
    assert [item["org_id"] for item in rest["addresses"]] == many_orgs[subaddresses.MAX_WRITE :]
    if refused:
        assert (code, document["error"], document["reason"]) == (1, "hub_refused", "addresses_incomplete")
        missing, record_id = many_orgs[subaddresses.MAX_WRITE :], record["header"]["id"]
        assert document["addresses_incomplete"] == _due(record_id, "forbidden", missing)
        assert "subscriptions addresses" in document["next"]
    else:
        assert (code, document["stored"]) == (0, True)


@pytest.mark.parametrize("primary", [True, False])
def test_an_organization_whose_member_key_is_missing_is_named_after_the_login(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, profile: Profile, primary: bool
) -> None:
    """Review 1 of #4258: with two organizations the write names the one whose key is here and ends the address stored
    for the other. The login is stored, and the command says which organization lacks the address and why."""
    reached, missing = MANY[0], MANY[-1]
    monkeypatch.setattr(subaddresses, "own_orgs", lambda _account: [reached, missing])
    monkeypatch.setattr(subaddresses, "_epoch", lambda _account, _org: 1)
    keys = {reached: bytes(range(32))}
    monkeypatch.setattr(subaddresses.Opener, "key", lambda _opener, org, _epoch: keys.get(org))
    held = None if primary else _nameless(hub, account)
    profile.answer = _profile_of(ACCOUNT)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "connect")
    assert (code, document["error"], document["reason"]) == (1, "hub_refused", "addresses_incomplete")
    assert document["addresses_incomplete"] == _due(held or _first_id(hub, account), "no_key", [missing])
    assert "subscriptions addresses" in document["next"]
    assert state_of(hub).address_puts == []
    [put] = state_of(hub).kind_puts if held is None else state_of(hub).puts
    assert ([item["org_id"] for item in put["addresses"]], "address" in put) == ([reached], True)
    if held is None:
        assert stored_body(hub, account)["token"] == TOKEN
    else:
        assert (stored(hub, account, held)["email"], state_of(hub).sealed[held]) == (ADDRESS, {reached})


@pytest.mark.parametrize("unknown", ["address", "key"])
def test_sync_makes_no_second_record_while_an_own_one_names_no_account(
    tool: Tool, hub: HubFake, account: User, unknown: str
) -> None:
    held = _own(hub, account, token="other-" + "o" * 30, email=LOCAL_ADDRESS)
    record = state_of(hub).records[held]["record"]
    if unknown == "key":
        state_of(hub).records[held]["record"] = {**record, "sig": record["sig"][::-1]}
    else:
        body = {"token": "other-" + "o" * 30, "email": None, "kind": "login_token"}
        state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"], document["email"]) == (False, claude.OWN_UNREADABLE, None)
    assert (document["unknown"], document["waiting"]) == ([held], [])
    assert (account.id, claude.KIND) not in hub.credentials
    # a person asks for it: the login is stored
    assert tool.run("claude", "connect")[1]["stored"] is True
    assert stored_body(hub, account)["token"] == TOKEN


@pytest.mark.parametrize("released", [True, False])
@pytest.mark.parametrize("unknown", ["address", "key"])
def test_sync_writes_the_record_that_holds_the_login_beside_one_of_an_unknown_account(
    tool: Tool, hub: HubFake, account: User, unknown: str, released: bool
) -> None:
    """A released one waits only for a record that does not open: that one may be the login token of this account."""
    held = _own(hub, account, use=CHOSEN["use"] if released else NOBODY)
    body = {"token": "other-" + "o" * 30, "email": None, "kind": "setup_token"}
    other = add(hub, account.id, sealed(hub, account, body))
    if unknown == "key":
        record = state_of(hub).records[other]["record"]
        state_of(hub).records[other]["record"] = {**record, "sig": record["sig"][::-1]}
    tool.claude_keychain(login(token=TOKEN + "b"))
    document = tool.run("claude", "sync")[1]
    assert (account.id, claude.KIND) not in hub.credentials
    if released and unknown == "key":
        assert (document["stored"], document["reason"]) == (False, claude.OWN_UNREADABLE), document
        assert (document["unknown"], document["waiting"]) == ([other], [held])
        assert stored(hub, account, held)["token"] == TOKEN
        return
    assert (document["stored"], document["version"]) == (True, 2), document
    assert stored(hub, account, held)["token"] == TOKEN + "b"


def _known_by_the_hub(hub: HubFake, account: User, kind: str) -> str:
    """An own record whose body names no address, while the hub keeps the one of its account beside it."""
    body = {"token": "other-" + "o" * 30, "email": None, "kind": kind}
    held = add(hub, account.id, sealed(hub, account, body))
    _keeps(hub, account, held, LOCAL_ADDRESS.upper())
    return held


def _keeps(hub: HubFake, account: User, held: str, email: str, *, stored_for: str | None = None) -> None:
    """The hub keeps `email` beside the record `held` at version 1, also for the organization `stored_for`."""
    text = seal_owner_address(account.cred_keys[1], owner_id=account.id, epoch=1, record_id=held, email=email)
    orgs = [] if stored_for is None else [{"org_id": stored_for, "epoch": 1, "sealed": "x"}]
    entry = {"id": held, "kind": claude.KIND, "version": 1, "sealed": orgs, "due": []}
    state_of(hub).own_addresses = [{**entry, "address": {"epoch": 1, "sealed": text}, "owner_due": False}]


@pytest.mark.parametrize("moment", [(1, "after"), (2, "before"), (2, "after")])
def test_the_address_of_a_deleted_record_does_not_name_the_one_created_again(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, moment: tuple[int, str]
) -> None:
    """The record is deleted and created again under its ID at version 1 for another account, and its body names no
    address: after the first list, so before it is fetched, and around the second list. The address of the record before
    never leads the login into the new one."""
    held = _known_by_the_hub(hub, account, "login_token")
    other = {"token": "another-" + "a" * 30, "email": None, "kind": "login_token"}
    again = sealed(hub, account, other, record_id=held)
    lists: list[int] = []
    read = subscriptions.listing

    def listing(*args: Any, **options: Any) -> Any:
        lists.append(len(lists) + 1)
        if moment == (len(lists), "before"):
            replace()
        answer = read(*args, **options)
        if moment == (len(lists), "after"):
            replace()
        return answer

    def replace() -> None:
        state_of(hub).records[held]["record"] = again
        _keeps(hub, account, held, "other@example.com")

    monkeypatch.setattr(subscriptions, "listing", listing)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert document["stored"] is True, document
    assert document["subscription_id"] != held
    assert state_of(hub).records[held]["record"] == again
    assert (state_of(hub).puts, state_of(hub).address_puts) == ([], [])
    assert stored_body(hub, account)["token"] == TOKEN
    assert len(lists) == (2 if moment[0] == 1 else 4)  # a changed record is compared again from the start


@pytest.mark.parametrize("same", [False, True])
def test_a_primary_record_stored_while_an_own_one_moved_is_not_written_over(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, same: bool
) -> None:
    """The first comparison found no primary record and ended early, because an own record changed while its address
    was read. Another device stored a primary one meanwhile: the next comparison writes nothing over it, and says that
    the login is unchanged when that record holds the same one."""
    held = _known_by_the_hub(hub, account, "login_token")
    renewed = {"token": "another-" + "a" * 30, "email": None, "kind": "login_token"}
    moved = sealed(hub, account, renewed, record_id=held)
    primary = {"token": TOKEN if same else "other-" + "o" * 30, "email": "other@example.com", "kind": "login_token"}
    lists: list[int] = []
    read = subscriptions.listing

    def listing(*args: Any, **options: Any) -> Any:
        lists.append(len(lists) + 1)
        answer = read(*args, **options)
        if len(lists) == 2:  # the one the addresses are read from, after the own records were opened
            state_of(hub).records[held]["record"] = moved
            seal(hub, account, claude.KIND, primary)
        return answer

    monkeypatch.setattr(subscriptions, "listing", listing)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "sync")
    if same:
        assert (code, document["stored"], document["reason"]) == (0, False, "unchanged"), document
    else:
        assert (code, document["error"], document["hub_error"]) == (1, "hub_refused", "version_conflict"), document
    assert len(lists) == 2  # compared again, now with the primary record
    assert stored_body(hub, account) == primary
    assert state_of(hub).records[held]["record"] == moved


def test_a_hub_that_does_not_compare_the_signature_stores_nothing(
    tool: Tool, hub: HubFake, account: User, capsys: pytest.CaptureFixture[str]
) -> None:
    """The hub refuses the unknown field, and the record is created again for another account before the tool answers:
    the login is never sent without the signature, which would replace that account's."""
    held = _own(hub, account)
    other = {"token": "other-" + "o" * 30, "email": "other@example.com", "kind": "login_token"}
    again = sealed(hub, account, other, record_id=held)
    found = state_of(hub)
    found.knows_signature = False
    found.refused_field = lambda: found.records[held].update(record=again)
    tool.claude_keychain(login(token=TOKEN + "b"))
    code, document = tool.run("claude", "sync")
    assert (code, document["error"], document["reason"]) == (1, "hub_refused", "signature_hub_outdated")
    assert "must be updated first" in document["next"]
    assert ["expected_sig" in put for put in found.puts] == [True]
    assert found.records[held]["record"] == again
    assert (account.id, claude.KIND) not in hub.credentials
    # the service names the reason in its line as well
    found.records[held]["record"] = sealed(hub, account, {**other, "email": LOCAL_ADDRESS}, record_id=held)
    capsys.readouterr()
    assert tool.run("claude", "watch", "--iterations", "1")[1]["stored"] == 0
    assert "claude sync failed: hub_refused (signature_hub_outdated)" in capsys.readouterr().err


def test_an_own_record_is_found_by_the_address_the_hub_keeps(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    held = _known_by_the_hub(hub, account, "login_token")
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    # the address the provider named for the token stands before the one the hub keeps in another spelling
    assert (document["stored"], document["version"], document["email"]) == (True, 2, LOCAL_ADDRESS), document
    assert (stored(hub, account, held)["token"], stored(hub, account, held)["email"]) == (TOKEN, LOCAL_ADDRESS)
    assert len(profile.requests) == 1
    assert (account.id, claude.KIND) not in hub.credentials


def test_a_kept_setup_token_is_found_by_the_address_the_hub_keeps(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    held = _known_by_the_hub(hub, account, "setup_token")
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["reason"], document["email"]) == ("setup_token_kept", LOCAL_ADDRESS.upper())
    assert (len(profile.requests), state_of(hub).puts) == (1, [])
    assert stored(hub, account, held)["kind"] == "setup_token"
    assert (account.id, claude.KIND) not in hub.credentials


def _both(hub: HubFake, account: User, first: str, second: str) -> dict[str, str]:
    """Two own records of the local login's address, created in this order, by the kind of their login."""
    refresh = {"oauth_login": "kept-refresh"}
    return {
        kind: _own(hub, account, kind=kind, token=f"{kind}-" + "k" * 30, refresh_token=refresh.get(kind))
        for kind in (first, second)
    }


@pytest.mark.parametrize("other", ["oauth_login", "login_token"])
@pytest.mark.parametrize("turned", [False, True])
def test_a_setup_token_goes_into_the_own_setup_token_of_its_address(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, other: str, turned: bool
) -> None:
    """Whatever the order of the list, the login of another kind stays."""

    async def token(*_args: object) -> str:
        return "new-" + "n" * 30

    monkeypatch.setattr(claude, "claude_program", lambda _environ: "claude")
    monkeypatch.setattr(claude, "_run_setup_token", token)
    records = _both(hub, account, *(("setup_token", other) if turned else (other, "setup_token")))
    code, document = tool.run("claude", "setup-token", "--email", LOCAL_ADDRESS)
    assert (code, document["stored"], document["version"]) == (0, True, 2), document
    body = stored(hub, account, records["setup_token"])
    assert (body["token"], body["kind"], body["use"]) == ("new-" + "n" * 30, "setup_token", CHOSEN["use"])
    assert stored(hub, account, records[other])["token"] == f"{other}-" + "k" * 30
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("kind", ["login_token", "setup_token"])
@pytest.mark.parametrize("command", ["connect", "setup-token"])
@pytest.mark.parametrize("turned", [False, True])
def test_two_own_records_of_the_address_with_different_uses_take_no_login(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, command: str, kind: str, turned: bool
) -> None:
    """The address alone does not say which of them the login is of, so neither audience gets it: it becomes the primary
    one, which serves the own sessions, and the next `sync` finds it there."""

    async def token(*_args: object) -> str:
        return "new-" + "n" * 30

    monkeypatch.setattr(claude, "claude_program", lambda _environ: "claude")
    monkeypatch.setattr(claude, "_run_setup_token", token)
    uses = [{"pool": True, "orgs": []}, {"pool": False, "orgs": []}]
    held = [
        _own(hub, account, kind=kind, token=f"{at}-" + "k" * 30, use=use)
        for at, use in enumerate(uses[::-1] if turned else uses)
    ]
    tool.claude_keychain(login())
    named = ("--email", LOCAL_ADDRESS) if command == "setup-token" else ()
    code, document = tool.run("claude", command, *named)
    assert (code, document["stored"]) == (0, True), document
    assert document | _told(_first_id(hub, account)) == document
    assert stored_body(hub, account)["token"] == ("new-" + "n" * 30 if command == "setup-token" else TOKEN)
    assert [state_of(hub).records[item]["record"]["header"]["version"] for item in held] == [1, 1]
    assert state_of(hub).puts == []
    again = tool.run("claude", "sync")[1]
    assert again["reason"] == ("setup_token_kept" if command == "setup-token" else "unchanged")


# `sync` and `watch` exist for the first program alone: the devices renew the second one's logins themselves, so the
# tests of what is kept up to date unasked run over its records only.
POOL: dict[str, Any] = {"pool": True, "orgs": []}
NOBODY: dict[str, Any] = {"pool": False, "orgs": []}


def _two(hub: HubFake, account: User, records: list[tuple[str, dict[str, Any]]], turned: bool) -> list[str]:
    """Own records of the local login's address by kind and use, listed in this order or turned: their IDs."""
    ids = {
        at: _own(hub, account, kind=records[at][0], token=f"{at}-" + "k" * 30, use=records[at][1])
        for at in sorted(range(len(records)), reverse=turned)
    }
    return [ids[at] for at in range(len(records))]


@pytest.mark.parametrize("kinds", [("oauth_login",) * 2, ("setup_token",) * 2, ("login_token",) * 2])
@pytest.mark.parametrize("turned", [False, True])
def test_sync_stores_nothing_when_the_address_leaves_the_record_open(  # noqa: PLR0917
    tool: Tool,
    hub: HubFake,
    account: User,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    kinds: tuple[str, str],
    turned: bool,
) -> None:
    """Review 1 of #4321, finding 2: nobody asked for a login of the own sessions, so none is stored; `watch` says it
    once."""
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=lambda seconds: None))
    held = _two(hub, account, list(zip(kinds, (POOL, NOBODY), strict=True)), turned)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"], document["email"]) == (False, claude.OWN_AMBIGUOUS, None)
    capsys.readouterr()
    assert tool.run("claude", "watch", "--iterations", "3")[1] == {"ok": True, "runs": 3, "stored": 0}
    assert capsys.readouterr().err.count("claude sync waits (own_ambiguous)") == 1
    assert [state_of(hub).records[item]["record"]["header"]["version"] for item in held] == [1, 1]
    assert (state_of(hub).puts, (account.id, claude.KIND) in hub.credentials) == ([], False)


@pytest.mark.parametrize("use", [CHOSEN["use"], POOL, NOBODY], ids=["organization", "pool", "nobody"])
@pytest.mark.parametrize("beside", ["setup_token", "oauth_login"])
@pytest.mark.parametrize("turned", [False, True])
def test_sync_goes_on_with_the_login_token_beside_another_kind_of_login(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, use: dict[str, Any], beside: str, turned: bool
) -> None:
    """Review 1 of #4321, finding 2: the one login token of the address is the login `sync` keeps up to date, and
    whom it serves holds the login of that address already."""
    records = [("login_token", use), (beside, NOBODY if use != NOBODY else POOL)]
    held, left = _two(hub, account, records, turned)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["version"], document["subscription_id"]) == (True, 2, held), document
    body = stored(hub, account, held)
    assert (body["token"], body["use"]) == (TOKEN, use)
    assert state_of(hub).records[left]["record"]["header"]["version"] == 1
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("command", ["sync", "connect"])
@pytest.mark.parametrize("use", [CHOSEN["use"], POOL, NOBODY], ids=["organization", "pool", "nobody"])
def test_a_released_record_takes_no_login_while_an_own_account_is_unknown(
    tool: Tool, hub: HubFake, account: User, command: str, use: dict[str, Any]
) -> None:
    """Review 1 of #4321, finding 3: the record that names no address may be the one of the login."""
    held = _own(hub, account, token="held-" + "k" * 30, use=use)
    other = _own(hub, account, token="other-" + "o" * 30)
    body = {"token": "other-" + "o" * 30, "email": None, "kind": "login_token"}
    state_of(hub).records[other]["record"] = sealed(hub, account, body, record_id=other)
    tool.claude_keychain(login())
    document = tool.run("claude", command)[1]
    released = use != NOBODY
    assert document["stored"] is (command == "connect" or not released), document
    assert document.get("reason") == (claude.OWN_UNREADABLE if command == "sync" and released else None)
    assert state_of(hub).records[held]["record"]["header"]["version"] == (1 if released else 2)
    assert ((account.id, claude.KIND) in hub.credentials) is (command == "connect" and released)


def _without_an_address(hub: HubFake, account: User, kind: str) -> str:
    """An own record that opens and whose address nothing names."""
    refresh = {"refresh_token": "kept-refresh"} if kind == "oauth_login" else {}
    body = {"token": f"{kind}-" + "o" * 30, "email": None, "kind": kind, **refresh}
    return add(hub, account.id, sealed(hub, account, body))


@pytest.mark.parametrize("command", [("watch", "--iterations", "1"), ("connect",)], ids=["watch", "connect"])
@pytest.mark.parametrize("use", [CHOSEN["use"], POOL], ids=["organization", "pool"])
@pytest.mark.parametrize("beside", ["setup_token", "oauth_login"])
def test_the_background_sync_renews_a_released_login_token_beside_another_login_without_an_address(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, command: tuple[str, ...], use: dict[str, Any], beside: str
) -> None:
    """Review 1 of #4321: whom the login token serves holds the login of this address already, so the new one goes
    there. A person who asks with `connect` gets a login of their own, as before."""
    held = _own(hub, account, use=use)
    other = _without_an_address(hub, account, beside)
    before = state_of(hub).records[other]["record"]
    tool.claude_keychain(login(token=TOKEN + "b"))
    document = tool.run("claude", *command)[1]
    asked = command == ("connect",)
    assert int(document["stored"]) == 1, document
    body = stored(hub, account, held)
    assert (body["token"], body["use"]) == (TOKEN if asked else TOKEN + "b", use)
    assert state_of(hub).records[other]["record"] == before
    assert ((account.id, claude.KIND) in hub.credentials) is asked


@pytest.mark.parametrize("unknown", ["address", "key"])
@pytest.mark.parametrize("way", ["login", "remove"])
def test_watch_names_the_released_login_that_waits_and_what_gets_it_renewed(  # noqa: PLR0917
    tool: Tool,
    hub: HubFake,
    account: User,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    unknown: str,
    way: str,
) -> None:
    """Both ways the text names get the released login renewed, and it names no address and no `connect` as a way."""
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=lambda seconds: None))
    held, other = _own(hub, account), _without_an_address(hub, account, "login_token")
    if unknown == "key":
        record = state_of(hub).records[other]["record"]
        state_of(hub).records[other]["record"] = {**record, "sig": record["sig"][::-1]}
    tool.claude_keychain(login(token=TOKEN + "b"))
    capsys.readouterr()
    assert tool.run("claude", "watch", "--iterations", "3")[1]["stored"] == 0
    said = capsys.readouterr().err
    assert said.count("claude sync waits (own_unreadable)") == 1
    assert f"the login of your released subscription {held} is not renewed until" in said
    for step in ("login", "remove"):
        assert f"`agent-platform subscriptions {step} --id {other}`" in said
    assert ("stores this login as a new one" in said, LOCAL_ADDRESS in said) == (False, False)
    if way == "remove":
        assert tool.run("subscriptions", "remove", "--id", other)[1]["status"] == "removed"
    else:  # as a device stores the login: one that renews itself, with its address
        body = {"token": "new-" + "n" * 30, "email": LOCAL_ADDRESS, "kind": "oauth_login", "refresh_token": "r"}
        state_of(hub).records[other]["record"] = sealed(hub, account, body, record_id=other, version=2)
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["subscription_id"]) == (True, held), document
    assert stored(hub, account, held)["token"] == TOKEN + "b"
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("argv", [(), ("--replace",)])
def test_a_released_login_of_another_kind_waits_for_every_unknown_account(
    tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...]
) -> None:
    """Whom it serves holds no login token of this address, so the narrower rule stays, also with `--replace`."""
    held = _own(hub, account, kind="setup_token", token="held-" + "k" * 30)
    other = _without_an_address(hub, account, "setup_token")
    tool.claude_keychain(login())
    document = tool.run("claude", "sync", *argv)[1]
    assert (document["stored"], document["reason"]) == (False, claude.OWN_UNREADABLE), document
    assert (document["unknown"], document["waiting"]) == ([other], [])
    assert (state_of(hub).puts, (account.id, claude.KIND) in hub.credentials) == ([], False)
    assert stored(hub, account, held)["kind"] == "setup_token"


def test_two_released_login_tokens_stay_open_beside_another_login_without_an_address(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Their different uses hold the login back, not the other kind of login."""
    _two(hub, account, [("login_token", POOL), ("login_token", CHOSEN["use"])], turned=False)
    _without_an_address(hub, account, "setup_token")
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["reason"]) == (False, claude.OWN_AMBIGUOUS), document
    assert (state_of(hub).puts, (account.id, claude.KIND) in hub.credentials) == ([], False)


# --- whose login the token is, and who gets it (Review 2 of #4350) ---


@pytest.mark.parametrize("command", [("sync",), ("sync", "--replace"), ("connect",), ("connect", "--replace")])
@pytest.mark.parametrize("use", [CHOSEN["use"], POOL, NOBODY], ids=["organization", "pool", "nobody"])
@pytest.mark.parametrize("beside", [None, "setup_token"])
def test_the_local_address_alone_gives_no_record_the_login(  # noqa: PLR0917 - the cases
    tool: Tool,
    hub: HubFake,
    account: User,
    profile: Profile,
    command: tuple[str, ...],
    use: dict[str, Any],
    beside: str | None,
) -> None:
    """The keychain holds another account's login than the local file names, and the provider refuses the profile: the
    record of the file's address, released or not, keeps its login. What a person asks for with `connect` serves the
    own sessions alone."""
    profile.answer = _refuses
    held = _own(hub, account, token="held-" + "h" * 30, use=use)
    if beside is not None:
        _without_an_address(hub, account, beside)
    before = state_of(hub).records[held]["record"]
    tool.claude_keychain(login())
    document = tool.run("claude", *command)[1]
    assert (state_of(hub).records[held]["record"], state_of(hub).puts) == (before, []), document
    if command[0] == "sync":
        assert (document["stored"], document["reason"], document["waiting"]) == (False, claude.OWN_UNPROVEN, [held])
        assert (account.id, claude.KIND) not in hub.credentials
    else:
        assert document | _told(_first_id(hub, account)) == document
        assert stored_body(hub, account)["token"] == TOKEN


def test_an_account_without_an_address_of_the_provider_is_no_proof(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """The provider names the account and no address, the local file the address beside the same account: the address is
    still the file's word."""
    profile.answer = _profile_of(ACCOUNT, email=None)
    held = _own(hub, account, token="held-" + "h" * 30)
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document.get("reason"), document.get("waiting")) == (claude.OWN_UNPROVEN, [held]), document
    assert state_of(hub).puts == []


def test_sync_makes_no_record_of_an_unproven_login_beside_one_of_another_address(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """The login may be the one of the other record, whose address the local file does not name."""
    profile.answer = _refuses
    _own(hub, account, token="held-" + "h" * 30, email="other@example.com")
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert (document.get("reason"), document.get("waiting")) == (claude.OWN_UNPROVEN, []), document
    assert (state_of(hub).puts, (account.id, claude.KIND) in hub.credentials) == ([], False)
    # a person asks for it: the login of the own sessions
    assert tool.run("claude", "connect")[1]["stored"] is True


def test_the_same_token_gets_no_address_of_the_local_file(
    tool: Tool, hub: HubFake, account: User, profile: Profile
) -> None:
    """Nothing names the address of the record that holds the token: the one of the local file may be another
    account's, and it would reach the organization the record is released to."""
    profile.answer = _refuses
    held = _own(hub, account)
    body = {**stored(hub, account, held), "email": None}
    before = state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    tool.claude_keychain(login())
    document = tool.run("claude", "connect")[1]
    assert (document["stored"], document.get("reason")) == (False, "unchanged"), document
    assert document | _told(held, CHOSEN["use"]) == document
    assert (state_of(hub).records[held]["record"], state_of(hub).address_puts) == (before, [])
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("command", [("sync",), ("sync", "--replace"), ("connect",), ("watch", "--iterations", "1")])
@pytest.mark.parametrize("use", [CHOSEN["use"], POOL, NOBODY], ids=["organization", "pool", "nobody"])
@pytest.mark.parametrize("sibling", [False, True], ids=["alone", "beside-the-other-account"])
def test_an_address_nobody_proved_never_leads_another_accounts_login_into_a_record(  # noqa: PLR0917 - the cases
    tool: Tool,
    hub: HubFake,
    account: User,
    profile: Profile,
    command: tuple[str, ...],
    use: dict[str, Any],
    sibling: bool,
) -> None:
    """Review 2 of #4375, the whole sequence: the record holds the token of one account and names no address, the
    provider names the account alone and the local file the address of another one. That address was stored on the
    record, and the next verified login of the other account took the place of the first one's, there and in every
    record like it."""
    held = _own(hub, account, use=use)
    body = {**stored(hub, account, held), "email": None}
    before = state_of(hub).records[held]["record"] = sealed(hub, account, body, record_id=held)
    if sibling:
        _own(hub, account, use=use, token="other-" + "o" * 30)
    profile.answer = _profile_of(ACCOUNT, email=None)
    tool.claude_keychain(login())
    for _round in range(2):
        document = tool.run("claude", *command)[1]
        assert int(document["stored"]) == 0, document
        if command[0] != "watch":
            assert document | {"reason": "unchanged", "email": None, **_told(held, use)} == document
    assert (state_of(hub).records[held]["record"], state_of(hub).address_puts) == (before, [])
    # the other account, by the provider's word
    profile.answer = _profile_of(OTHER_ACCOUNT, LOCAL_ADDRESS)
    tool.claude_keychain(login(token=TOKEN + "b"))
    tool.run("claude", *command)
    assert state_of(hub).records[held]["record"] == before
    assert stored(hub, account, held)["token"] == TOKEN


def test_watch_says_once_that_nothing_proves_whose_login_it_is_and_goes_on_when_the_provider_does(  # noqa: PLR0917
    tool: Tool,
    hub: HubFake,
    account: User,
    profile: Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    named, profile.answer = profile.answer, _refuses
    held = _own(hub, account, token="held-" + "h" * 30)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 3:
            profile.answer = named

    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=sleep))
    tool.claude_keychain(login())
    half = str(claude.ASK_AGAIN_S // 2)
    assert tool.run("claude", "watch", "--interval", half, "--iterations", "3")[1]["stored"] == 0
    said = capsys.readouterr().err
    assert said.count("claude sync waits (own_unproven)") == 1
    assert f"the login of your subscription {held} is not renewed until the provider names it" in said
    assert ("stores this login as a new one" in said, LOCAL_ADDRESS in said) == (False, False)
    assert len(profile.requests) == 2  # rounds 1 and 3: never the same token in every round
    slept.clear()
    profile.answer = _refuses
    assert tool.run("claude", "watch", "--interval", half, "--iterations", "5")[1]["stored"] == 1
    assert stored(hub, account, held)["token"] == TOKEN
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("command", ["sync", "connect"])
@pytest.mark.parametrize("use", [CHOSEN["use"], POOL, NOBODY], ids=["organization", "pool", "nobody"])
@pytest.mark.parametrize("turned", [False, True])
def test_every_equal_login_token_of_the_address_is_renewed(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, command: str, use: dict[str, Any], turned: bool
) -> None:
    """Finding 6: with one of them alone renewed, the next sync found the token there and left the other one stale. The
    hub refuses an account twice for a primary record alone, so both take it, each over the state that was compared."""
    *equal, setup = _two(hub, account, [("login_token", use), ("login_token", use), ("setup_token", use)], turned)
    tool.claude_keychain(login())
    document = tool.run("claude", command)[1]
    assert document["stored"] is True, document
    assert sorted([document["subscription_id"], *document["renewed"]]) == sorted(equal)
    assert "waiting" not in document
    bodies = [stored(hub, account, item) for item in equal]
    assert [(body["token"], body["use"], body["name"]) for body in bodies] == [(TOKEN, use, CHOSEN["name"])] * 2
    assert [put["expected_version"] for put in state_of(hub).puts] == [1, 1]
    assert stored(hub, account, setup)["token"] == "2-" + "k" * 30  # a login of its own
    assert (account.id, claude.KIND) not in hub.credentials
    assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
    assert len(state_of(hub).puts) == 2


@pytest.mark.parametrize("named", [True, False])
def test_a_login_token_left_stale_beside_the_same_token_is_renewed_by_the_next_sync(
    tool: Tool, hub: HubFake, account: User, profile: Profile, named: bool
) -> None:
    """One of two equal records holds the token already: the other one still gets it, only by the provider's word."""
    held, stale = _own(hub, account), _own(hub, account, token="stale-" + "s" * 30)
    if not named:
        profile.answer = _refuses
    tool.claude_keychain(login())
    document = tool.run("claude", "sync")[1]
    assert state_of(hub).records[held]["record"]["header"]["version"] == 1
    if named:
        assert (document["stored"], document.get("subscription_id")) == (True, stale), document
        assert stored(hub, account, stale)["token"] == TOKEN
        assert tool.run("claude", "sync")[1]["reason"] == "unchanged"
        assert len(profile.requests) == 1
    else:
        assert (document["reason"], document.get("waiting")) == (claude.OWN_UNPROVEN, [stale]), document
        assert state_of(hub).puts == []


@pytest.mark.parametrize("beside", ["changed", "refused", "address-due"])
def test_what_an_equal_record_misses_does_not_hide_the_stored_login(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, beside: str
) -> None:
    """The further record is written only in the state that was compared; the next sync goes on with it."""
    last, first = sorted(_own(hub, account, token=f"{at}-" + "k" * 30) for at in range(2))
    write, again = subscriptions.change, list[bool]()

    def change(account_: Any, record_id: str, *args: Any, **options: Any) -> Any:
        if record_id != last or again:
            return write(account_, record_id, *args, **options)
        again.append(True)
        if beside == "refused":
            raise PlatformError("hub_refused", hub_error="forbidden")
        if beside == "changed":
            body = {**stored(hub, account, last), "name": "Renamed"}
            state_of(hub).records[last]["record"] = sealed(hub, account, body, record_id=last, version=2)
            return write(account_, record_id, *args, **options)
        result = write(account_, record_id, *args, **options)
        due = _due(last, "forbidden", MANY[:1])
        raise PlatformError("hub_refused", **{**result, "reason": "addresses_incomplete", "addresses_incomplete": due})

    monkeypatch.setattr(subscriptions, "change", change)
    tool.claude_keychain(login())
    code, document = tool.run("claude", "sync")
    assert (document["stored"], document["subscription_id"], stored(hub, account, first)["token"]) == (
        True,
        first,
        TOKEN,
    ), document
    if beside == "address-due":
        assert (code, document["reason"], document["renewed"]) == (1, "addresses_incomplete", [last])
        assert document["addresses_incomplete"] == _due(last, "forbidden", MANY[:1])
        assert "subscriptions addresses" in document["next"]
        assert stored(hub, account, last)["token"] == TOKEN
        return
    assert (code, document["waiting"], stored(hub, account, last)["token"] == TOKEN) == (1, [last], False)
    assert document["error"] == "partly_refused"
    document = tool.run("claude", "sync")[1]
    assert (document["stored"], document["subscription_id"]) == (True, last), document
    body = stored(hub, account, last)
    assert (body["token"], body["name"]) == (TOKEN, "Renamed" if beside == "changed" else CHOSEN["name"])


def test_a_login_token_its_owner_logged_out_stays_out_beside_an_equal_one(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The hub lists the newest first: that place gives the logged-out one no login either."""
    held, stale = (_own(hub, account, token=f"{at}-" + "k" * 30) for at in range(2))
    out = _own(hub, account, token=None)
    tool.claude_keychain(login())
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert "token" not in stored(hub, account, out)
    assert [stored(hub, account, item)["token"] for item in (held, stale)] == [TOKEN, TOKEN]


@pytest.mark.parametrize("turned", [False, True])
def test_a_replacing_login_token_leaves_the_full_login(tool: Tool, hub: HubFake, account: User, turned: bool) -> None:
    kinds = ("setup_token", "oauth_login") if turned else ("oauth_login", "setup_token")
    records = _both(hub, account, *kinds)
    tool.claude_keychain(login())
    assert tool.run("claude", "connect", "--replace")[1]["stored"] is True
    assert stored(hub, account, records["setup_token"])["token"] == TOKEN
    assert stored(hub, account, records["oauth_login"])["refresh_token"] == "kept-refresh"


def test_a_conflict_the_hub_answers_compares_the_own_records_again(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _own(hub, account)
    compared = _meanwhile(monkeypatch, lambda: None)
    state_of(hub).conflicts = 2  # both attempts of the first write
    tool.claude_keychain(login(token=TOKEN + "b"))
    assert tool.run("claude", "sync")[1]["stored"] is True
    assert (len(compared), len(state_of(hub).puts)) == (2, 3)
    assert stored(hub, account, held)["token"] == TOKEN + "b"
    assert (account.id, claude.KIND) not in hub.credentials


def test_the_primary_record_is_still_the_one_of_the_local_login(tool: Tool, hub: HubFake, account: User) -> None:
    tool.claude_keychain(login())
    tool.run("claude", "connect")
    held = _own(hub, account)
    tool.claude_keychain(login(token=TOKEN + "b"))
    assert tool.run("claude", "sync")[1]["version"] == 2
    assert stored_body(hub, account)["token"] == TOKEN + "b"
    assert stored(hub, account, held)["token"] == TOKEN


@pytest.mark.parametrize(
    "document",
    [
        "{not json",
        b"\xff\xfe{}",
        [],
        {"oauthAccount": "x"},
        {"oauthAccount": {"emailAddress": "no-at-sign", "accountUuid": ACCOUNT}},
        {"oauthAccount": {"emailAddress": 5, "accountUuid": 5}},
    ],
)
def test_a_local_account_file_that_names_no_address(tool: Tool, document: object) -> None:
    _local(tool, document)
    assert claude.local_account(tool.env).email is None


def test_the_local_account(tool: Tool, local_login: Path) -> None:
    local_login.unlink()
    assert claude.local_account(tool.env) == claude.LocalAccount(None, None)  # no file
    _local(tool, _oauth_account(uuid="not-a-uuid"))
    assert claude.local_account(tool.env) == claude.LocalAccount(LOCAL_ADDRESS, None)
    _local(tool, _oauth_account())
    assert claude.local_account(tool.env) == claude.LocalAccount(LOCAL_ADDRESS, REF)


def test_default_account_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert claude.account_file({}) == tmp_path / ".claude.json"
    assert claude.account_file({"CLAUDE_CONFIG_DIR": "/c"}) == Path("/c") / ".claude.json"


def test_email_of() -> None:
    named, local = claude.Named(REF, ADDRESS), claude.LocalAccount(LOCAL_ADDRESS, REF)
    assert claude.email_of(named, local) == ADDRESS
    assert claude.email_of(claude.Named(REF, None), local) == LOCAL_ADDRESS
    assert claude.email_of(claude.Named(OTHER_REF, None), local) is None
    assert claude.email_of(None, local) == LOCAL_ADDRESS
    assert claude.email_of(None, None) is None
    assert claude.email_of(None, claude.LocalAccount(None, REF)) is None


# --- setup-token ---

WRAPPER = """#!{python}
import json, os, sys, threading, time
from agent_doubles.login_cli import cli, codes
variant = os.environ.get("DOUBLE_VARIANT", "ok")
if sys.argv[1:] != ["setup-token"]:
    sys.exit(2)
if variant == "exit":
    print("nothing to see")
    sys.exit(0)
read, write = os.pipe()
seed = "double"

def browser(argv, **kwargs):
    # the user clicks Authorize; the program's own localhost callback receives the code (no code is typed)
    code = codes.auth_code(seed, 1) if variant == "ok" else "wrong"
    def later():
        time.sleep(0.5)
        os.write(write, (code + "#" + codes.oauth_state(seed) + "\\r").encode())
    threading.Thread(target=later, daemon=True).start()

class Answer:
    def __init__(self, data):
        self.data = data
    def read(self, *args):
        return self.data
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False

def urlopen(request, **kwargs):
    sent = json.loads(request.data)
    if sent["code"] != codes.auth_code(seed, 1):
        import io, urllib.error
        detail = io.BytesIO(b'{{"error_description": "Invalid code"}}')
        raise urllib.error.HTTPError(request.full_url, 400, "bad", {{}}, detail)
    answer = {{"access_token": codes.access_token(seed, 1), "expires_in": codes.TOKEN_LIFETIME}}
    return Answer(json.dumps(answer).encode())

argv = ["setup-token", "--auth-url", "https://auth.invalid", "--prompt-delay", "0.05", "--code-timeout", "3"]
sys.exit(cli.main(argv, stdin_fd=read, environ={{"BROWSER": "browser"}}, run=browser, urlopen=urlopen))
"""


@pytest.fixture
def claude_double(tool: Tool) -> Callable[[str], dict[str, str]]:
    program = tool.root / "bin" / "claude"
    program.write_text(WRAPPER.format(python=sys.executable))
    program.chmod(program.stat().st_mode | stat.S_IXUSR)

    def env(variant: str) -> dict[str, str]:
        return {"AGENT_PLATFORM_CLAUDE": str(program), "DOUBLE_VARIANT": variant}

    return env


def test_setup_token_with_the_login_double(
    tool: Tool, hub: HubFake, account: User, claude_double: Callable[[str], dict[str, str]]
) -> None:
    code, document = tool.run("claude", "setup-token", "--email", ADDRESS, env=claude_double("ok"))
    assert (code, document["kind"], document["stored"]) == (0, "setup_token", True), document
    body = stored_body(hub, account)
    assert body == {"token": codes.access_token("double", 1), "email": ADDRESS, "kind": "setup_token"}
    assert _sent_address(hub, account) == ADDRESS
    assert body["token"] not in json.dumps(document)
    # a later login token does not replace it
    tool.claude_keychain(login())
    assert tool.run("claude", "sync")[1]["reason"] == "setup_token_kept"


def test_setup_token_names_its_address_before_the_program_starts(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1892 section 6e: nothing names the account of a setup token, so its address is asked for first."""

    def started(*_args: object) -> str:
        raise AssertionError("the program was looked for")

    monkeypatch.setattr(claude, "claude_program", started)
    for argv, reason in (((), "email_required"), (("--email", "nobody"), "email")):
        code, refused = tool.run("claude", "setup-token", *argv)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", reason)
    assert (account.id, claude.KIND) not in hub.credentials


@pytest.mark.parametrize("variant", ["wrong", "exit"])
def test_setup_token_failures(
    tool: Tool, account: User, claude_double: Callable[[str], dict[str, str]], variant: str
) -> None:
    failed = tool.run("claude", "setup-token", "--email", ADDRESS, env=claude_double(variant))[1]
    assert failed["error"] == "setup_token_failed"


def test_setup_token_timeout(
    tool: Tool, account: User, claude_double: Callable[[str], dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude, "SETUP_TIMEOUT_S", 0.2)
    failed = tool.run("claude", "setup-token", "--email", ADDRESS, env=claude_double("ok"))[1]
    assert failed["error"] == "setup_token_failed"


def test_setup_token_without_the_program(tool: Tool, account: User, tmp_path: Path) -> None:
    argv = ("claude", "setup-token", "--email", ADDRESS)
    assert tool.run(*argv, env={"PATH": str(tmp_path)})[1]["error"] == "claude_cli_missing"
    garbage = tmp_path / "claude"
    garbage.write_bytes(b"\x00\x01binary")
    garbage.chmod(0o755)
    result = tool.run(*argv, env={"AGENT_PLATFORM_CLAUDE": str(garbage)})[1]
    assert result["error"] == "claude_cli_missing"


def test_claude_program_from_path(tmp_path: Path) -> None:
    program = tmp_path / "claude"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    assert claude.claude_program({"PATH": str(tmp_path)}) == str(program)
    program.chmod(0o644)
    with pytest.raises(PlatformError):
        claude.claude_program({"AGENT_PLATFORM_CLAUDE": str(program)})
