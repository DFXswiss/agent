"""U-RUN-login (KOR-71, ADR-092 section 1): what the full login reads - the code page's link on the screen, the store
of the program (`.credentials.json`, the address in `.claude.json`) with its checks - and the refusing `security`
that keeps every login out of the keychain."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from agent_runner.login import capture, full_login, setup_token
from agent_runner.login.full_login import (
    FullLogin,
    LoginUnusable,
    expiry_text,
    read_login,
    scopes_of,
    screen_url,
    write_security,
)
from agent_runner.login.relay import login_env
from agent_runner.login.screen import Screen
from agent_runner.sessions.records import time_text

WRONG_CODE = json.loads((Path(__file__).parent / "fixtures" / "auth-login-2.1.355-wrong-code.json").read_text())
"""Raw PTY output of `claude auth login --claudeai --email …` 2.1.355 (no account, a deliberately wrong code; the
short authorize URL redacted): the program ends at once with `full_login.REFUSED_LABEL` and exit 1."""
URL = "https://claude.example/oauth/authorize?code=true&state=s"
LOOPBACK = "http://127.0.0.1:8080/oauth/authorize?x=1"
ACCESS = "access-token-of-a-test"
REFRESH = "refresh-token-of-a-test"
EXPIRES = 1_795_000_000_000


def store(config: Path, oauth: Any = None, *, account: Any = None, raw: bytes | None = None) -> None:
    config.mkdir(exist_ok=True)
    data = {
        "accessToken": ACCESS,
        "refreshToken": REFRESH,
        "expiresAt": EXPIRES,
        "scopes": ["user:profile", "user:inference", "user:sessions:claude_code"],
        "subscriptionType": "max",
        "rateLimitTier": "default_claude_max_20x",
    }
    if isinstance(oauth, dict):
        data.update(oauth)
    document = raw if raw is not None else json.dumps({"claudeAiOauth": data if oauth != "absent" else None}).encode()
    (config / full_login.STORE).write_bytes(document)
    if account is not None:
        (config / full_login.ACCOUNT_FILE).write_text(json.dumps(account))


def test_the_private_security_comes_first_and_reports_not_found_or_refuses(tmp_path: Path) -> None:
    script = write_security(tmp_path)
    assert script.stat().st_mode & 0o777 == 0o700
    for arguments, expected in (
        (["find-generic-password", "-s", "x", "-w"], 44),
        (["delete-generic-password", "-s", "x"], 44),
        (["add-generic-password", "-s", "x", "-X", "00"], 1),
        (["-i"], 1),
        ([], 1),
    ):
        done = subprocess.run([str(script), *arguments], input=b"placeholder\n", capture_output=True, check=False)
        assert done.returncode == expected
        assert done.stdout == done.stderr == b""
    assert list(tmp_path.iterdir()) == [script]
    env = login_env(tmp_path, "/opt/claude/bin/claude", tmp_path)
    assert env["PATH"].split(os.pathsep)[:2] == [str(tmp_path), "/opt/claude/bin"]
    assert login_env(tmp_path, "/opt/claude/bin/claude")["PATH"].split(os.pathsep)[0] == "/opt/claude/bin"
    with pytest.raises(FileExistsError):
        write_security(tmp_path)


@pytest.mark.parametrize(
    ("label", "rows", "found"),
    [
        (full_login.VISIT_LABEL, ["Opening browser to sign in…"], None),
        (full_login.VISIT_LABEL, [full_login.VISIT_LABEL, ""], None),
        (full_login.VISIT_LABEL, [full_login.VISIT_LABEL, "Paste code here if prompted >"], None),
        (
            full_login.VISIT_LABEL,
            ["  If the browser didn't open, visit:  ", URL[:30], URL[30:], "", "Paste code here if prompted >"],
            URL,
        ),
        (full_login.VISIT_LABEL, [full_login.VISIT_LABEL, URL, "Paste code here if prompted >"], URL),
        (full_login.VISIT_LABEL, [full_login.VISIT_LABEL, LOOPBACK, setup_token.PROMPT_LABEL], LOOPBACK),
        (setup_token.URL_LABEL, [setup_token.URL_LABEL, "", URL, "", setup_token.PROMPT_LABEL], URL),
        (
            setup_token.URL_LABEL,
            [setup_token.URL_LABEL, "", "", URL[:20], URL[20:], setup_token.PROMPT_LABEL],
            URL,
        ),
        (full_login.VISIT_LABEL, [full_login.VISIT_LABEL, URL, "", "Paste code here if prompted >"], URL),
        (setup_token.URL_LABEL, [setup_token.URL_LABEL, URL], None),
        (setup_token.URL_LABEL, [setup_token.URL_LABEL, "", ""], None),
        (setup_token.URL_LABEL, [setup_token.URL_LABEL, "", "ftp://x"], None),
        (full_login.VISIT_LABEL, ["Opening browser to sign in…", URL, setup_token.PROMPT_LABEL], None),
        (full_login.VISIT_LABEL, [setup_token.URL_LABEL, "", URL, "", setup_token.PROMPT_LABEL], None),
    ],
)
def test_the_link_is_read_from_the_rows_after_the_label(label: str, rows: list[str], found: str | None) -> None:
    assert screen_url(rows, label) == found


def test_the_real_program_ends_a_refused_code_with_its_own_text() -> None:
    """The full login of the pinned program (CLI-355 decision 7): the link and the input field before the code; after a
    wrong code the refusal row `REFUSED_LABEL`, not `setup_token.ERROR_LABEL`, and the program ended with exit 1."""
    assert WRONG_CODE["claude_code"] == setup_token.CHECKED_VERSION
    assert (WRONG_CODE["running_after_error"], WRONG_CODE["exit_status"]) == (False, 1)
    stream, offset = WRONG_CODE["stream"], WRONG_CODE["offset_code_typed"]
    before = Screen(50, 1000)
    before.feed(stream[:offset])
    lines = before.lines()
    assert screen_url(lines) == "https://claude.ai/oauth/authorize?REDACTEDSHORTCODE"
    assert setup_token.shown(lines, setup_token.PROMPT_LABEL)
    assert not setup_token.shown(lines, full_login.REFUSED_LABEL)
    after = Screen(50, 1000)
    after.feed(stream)
    lines = after.lines()
    assert setup_token.shown(lines, full_login.REFUSED_LABEL)
    assert not setup_token.shown(lines, setup_token.ERROR_LABEL)
    assert not any("Couldn't save your login" in line for line in lines)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://x/y",
        "http://example.test/x",
        "https://" + "a" * capture.MAX_URL,
        "https://exämple.test/x",
        "https://a b",
    ],
)
def test_a_link_out_of_form_is_refused(url: str) -> None:
    with pytest.raises(capture.UrlInvalid):
        screen_url([full_login.VISIT_LABEL, url, setup_token.PROMPT_LABEL])


def test_a_setup_token_link_out_of_form_is_refused() -> None:
    with pytest.raises(capture.UrlInvalid):
        screen_url([setup_token.URL_LABEL, "", "ftp://x", "", setup_token.PROMPT_LABEL], setup_token.URL_LABEL)


def test_the_login_is_read_with_plan_and_address(tmp_path: Path) -> None:
    store(tmp_path, account={"oauthAccount": {"emailAddress": "team@example.com"}})
    found = read_login(tmp_path)
    assert found == FullLogin(
        token=ACCESS,
        refresh_token=REFRESH,
        expires_at="2026-11-18T11:06:40.000Z",
        scopes=("user:inference", "user:profile", "user:sessions:claude_code"),
        subscription_type="max",
        rate_limit_tier="default_claude_max_20x",
        email="team@example.com",
    )
    assert ACCESS not in repr(found)
    assert REFRESH not in repr(found)
    assert found.body() == {
        "token": ACCESS,
        "refresh_token": REFRESH,
        "expires_at": "2026-11-18T11:06:40.000Z",
        "scopes": ["user:inference", "user:profile", "user:sessions:claude_code"],
        "email": "team@example.com",
        "kind": "oauth_login",
        "subscription_type": "max",
        "rate_limit_tier": "default_claude_max_20x",
    }


@pytest.mark.parametrize(
    "account",
    [None, {"oauthAccount": None}, {"oauthAccount": {"emailAddress": "no-at"}}, {"oauthAccount": {"emailAddress": 7}}],
)
def test_an_unknown_address_and_plan_are_left_out(tmp_path: Path, account: Any) -> None:
    store(tmp_path, {"subscriptionType": None, "rateLimitTier": "with space"}, account=account)
    found = read_login(tmp_path)
    assert (found.email, found.subscription_type, found.rate_limit_tier) == (None, None, None)
    assert set(found.body()) == {"token", "refresh_token", "expires_at", "scopes", "email", "kind"}


def test_the_end_of_the_login_is_read_where_the_store_tells_it(tmp_path: Path) -> None:
    now, day = int(time.time()), 86_400
    store(tmp_path, {"refreshTokenExpiresAt": (now + 30 * day) * 1000})
    found = read_login(tmp_path)
    assert found.ends_at == time_text(now + 30 * day)
    assert found.body()["login_ends_at"] == found.ends_at
    odd: list[Any] = [None, True, "soon", 0, -1, now, now * 1000, (now + day) * 1000, full_login.MAX_EXPIRY_MS + 1, {}]
    for value in odd:
        store(tmp_path, {"refreshTokenExpiresAt": value})
        found = read_login(tmp_path)
        assert found.ends_at is None, value
        assert "login_ends_at" not in found.body()


def test_an_end_of_a_login_is_a_time_ahead_and_a_near_one_needs_a_known_end() -> None:
    now, shortest = 1_790_000_000.0, full_login.SHORTEST_LOGIN
    assert full_login.login_end(shortest, now, lasts=True) is None
    assert full_login.login_end(shortest + 1, now, lasts=True) == time_text(now + shortest + 1)
    assert full_login.login_end(1, now, lasts=True, known=True) == time_text(now + 1)
    assert full_login.login_end(0, now, lasts=True, known=True) is None
    assert full_login.login_end(float("nan"), now) is None
    assert full_login.login_end(full_login.MAX_EXPIRY_MS, now) == "9999-12-31T23:59:59.000Z"
    assert full_login.login_end(full_login.MAX_EXPIRY_MS, now, lasts=True) is None  # beyond the last time


def test_a_login_for_another_address_than_the_automation_signed_in_with_is_refused(tmp_path: Path) -> None:
    store(tmp_path, account={"oauthAccount": {"emailAddress": "other@example.com"}})
    with pytest.raises(LoginUnusable) as refused:
        read_login(tmp_path, "team@example.com")
    assert refused.value.code == "token_invalid"
    # the same address in another case is the account signed in with
    assert read_login(tmp_path, "Other@Example.com").email == "other@example.com"


def test_a_login_without_an_address_is_refused_when_the_automation_signed_in(tmp_path: Path) -> None:
    store(tmp_path / "silent")
    with pytest.raises(LoginUnusable) as refused:
        read_login(tmp_path / "silent", "team@example.com")
    assert refused.value.code == "token_invalid"
    # without an address of the automation (a code a person entered) the login stays readable
    assert read_login(tmp_path / "silent").email is None


def test_a_malformed_settings_file_gives_no_address(tmp_path: Path) -> None:
    store(tmp_path)
    (tmp_path / full_login.ACCOUNT_FILE).write_text("{not json")
    assert read_login(tmp_path).email is None
    os.remove(tmp_path / full_login.ACCOUNT_FILE)
    os.mkdir(tmp_path / full_login.ACCOUNT_FILE)  # not a regular file: never read
    assert read_login(tmp_path).email is None


@pytest.mark.parametrize(
    ("oauth", "raw", "code"),
    [
        ("absent", None, "token_invalid"),
        (None, b"{not json", "token_invalid"),
        (None, b"x" * (full_login.MAX_FILE + 1), "token_invalid"),
        ({"accessToken": ""}, None, "token_invalid"),
        ({"refreshToken": None}, None, "token_invalid"),
        ({"scopes": "user:profile"}, None, "token_invalid"),
        ({"scopes": ["User Profile"]}, None, "token_invalid"),
        ({"scopes": ["user:inference"] * 33}, None, "token_invalid"),
        ({"scopes": ["user:inference", "user:sessions:claude_code"]}, None, "scope_missing"),
        ({"scopes": ["user:profile"]}, None, "scope_missing"),
        ({"expiresAt": True}, None, "token_invalid"),
        ({"expiresAt": 0}, None, "token_invalid"),
        ({"expiresAt": "soon"}, None, "token_invalid"),
        ({"expiresAt": full_login.MAX_EXPIRY_MS + 1}, None, "token_invalid"),
    ],
)
def test_an_unusable_store_is_refused(tmp_path: Path, oauth: Any, raw: bytes | None, code: str) -> None:
    store(tmp_path, oauth, raw=raw)
    with pytest.raises(LoginUnusable) as refused:
        read_login(tmp_path)
    assert refused.value.code == code


def test_a_missing_or_linked_store_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LoginUnusable):
        read_login(tmp_path)  # the program kept the login elsewhere
    elsewhere = tmp_path / "elsewhere"
    store(elsewhere)
    (tmp_path / full_login.STORE).symlink_to(elsewhere / full_login.STORE)
    with pytest.raises(LoginUnusable):
        read_login(tmp_path)
    os.remove(tmp_path / full_login.STORE)
    os.mkdir(tmp_path / full_login.STORE)
    with pytest.raises(LoginUnusable):
        read_login(tmp_path)


def test_scopes_and_expiry_forms() -> None:
    assert scopes_of("user:profile user:inference user:profile") == ("user:inference", "user:profile")
    assert scopes_of([]) == ()
    assert expiry_text(1000) == "1970-01-01T00:00:01.000Z"
