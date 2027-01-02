"""What the full login of a further subscription reads (05-runner.md section 11.6, ADR-092 section 1, KOR-71).

`SUBSCRIPTION_LOGIN_ARGV` (default `claude auth login --claudeai`) runs like the setup-token relay (`relay.py`), with
three differences. Against Claude Code `setup_token.CHECKED_VERSION` (the golden's pin), the link and input field
were checked up to the code input (CLI-355, without an account); keychain behavior was checked past it with a real
account against 2.1.330 on 2026-11-30 and not again since:

- **The link.** The URL the program hands to `BROWSER` redirects to `http://localhost:<port>/callback`, which a user
  who is not at the device cannot reach. The link for the code page is on the screen, on the rows after
  `VISIT_LABEL` (`screen_url`, once `setup_token.PROMPT_LABEL` is shown below it); the input field is that one.
- **No keychain.** The program reaches the macOS keychain only through `security` in its `PATH`. The login's private
  `bin` directory comes first in `PATH` and holds `SECURITY_SCRIPT`, which answers lookups and deletes with 44
  (not found), refuses everything else with 1 and writes nothing (`write_security`). Measured with 2.1.330 on
  2026-11-30 past the code input: a failed lookup stops login ("Couldn't save your login …", exit 1); not found
  plus a refused write keeps the plaintext store inside the temporary directory. The keychain is never written.
- **The login.** After the program ended successfully, `read_login` reads `$CLAUDE_CONFIG_DIR/.credentials.json`
  (`claudeAiOauth`: `accessToken`, `refreshToken`, `expiresAt` in ms, `scopes`, `subscriptionType`, `rateLimitTier`)
  and the address of `$CLAUDE_CONFIG_DIR/.claude.json` (`oauthAccount.emailAddress`, optional): regular files of
  this account, opened without following links, at most `MAX_FILE` bytes. A login without `user:profile` and
  `user:inference` is `scope_missing`; a missing or malformed store is `token_invalid`, and so is - when the mailbox
  automation signed in - a login for which the program reports no address or another address than that one.
- **The end of the login.** `refreshTokenExpiresAt` of the same store (ms, optional) is when the login itself ends,
  whatever renews its access token; the record keeps it as `login_ends_at` (`login_end`). The name of the field is
  taken from public descriptions of the program and was not verified against a live login: a store without it, or with
  a value out of form, changes nothing.
- **A refused code.** The program ends at once with `REFUSED_LABEL` on the screen instead of `setup_token.ERROR_LABEL`;
  the relay answers `code_invalid` for either (`relay.LoginSession._complete`).

The tokens are kept in memory only; nothing here logs or returns text of the screen.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner.login import capture, setup_token
from agent_runner.sessions.records import time_text

VISIT_LABEL = "If the browser didn't open, visit:"
"""The row above the link of the code page."""
REFUSED_LABEL = "Couldn't log in: That code wasn't accepted"
"""The full login's answer to a refused code (`Couldn't log in: That code wasn't accepted. It may be incomplete, …`):
unlike `claude setup-token`, which shows `setup_token.ERROR_LABEL` and waits, the program ends at once with exit 1
(measured with 2.1.355, `fixtures/auth-login-2.1.355-wrong-code.json`). A failure to save the login (`Couldn't log in:
Couldn't save your login …`) is not a refused code."""
STORE = ".credentials.json"
STORE_KEY = "claudeAiOauth"
ACCOUNT_FILE = ".claude.json"
SECURITY = "security"
SECURITY_NOT_FOUND = 44
"""The exit code of the real `security` for errSecItemNotFound."""
SECURITY_SCRIPT = (
    "#!/bin/sh\n"
    'case "$1" in\n'
    f"  find-generic-password|delete-generic-password) exit {SECURITY_NOT_FOUND} ;;\n"
    "esac\n"
    "exit 1\n"
)
REQUIRED_SCOPES = frozenset({"user:profile", "user:inference"})
MAX_FILE = 64 * 1024
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
SCOPE_RE = re.compile(r"^[a-z_:]{1,64}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
EMAIL_RE = re.compile(r"^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$")
MAX_SCOPES = 32
MAX_EXPIRY_MS = 253402300799000
"""9999-12-31T23:59:59Z: a larger `expiresAt` is out of form."""
LOGIN_END = "login_ends_at"
"""The body field of either program's record that holds the end of the login (`login_end`)."""
SHORTEST_LOGIN = 7 * 86_400
"""Seconds: an end nearer than this when it is first told is the one of a refresh token that every renewal replaces, not
the one of the login (`login_end`)."""


class LoginUnusable(Exception):
    """The program's store holds no usable login (`code` of `contracts/requests/objects.json`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FullLogin:
    """A login read from the program's store (the tokens in memory only)."""

    token: str
    refresh_token: str
    expires_at: str
    scopes: tuple[str, ...]
    subscription_type: str | None
    rate_limit_tier: str | None
    email: str | None
    ends_at: str | None = None
    """When the login itself ends, None when the program does not say (`login_end`)."""

    def __repr__(self) -> str:  # never the tokens
        return f"FullLogin(scopes={list(self.scopes)}, expires_at={self.expires_at})"

    def body(self) -> dict[str, object]:
        """The `claude_subscription` body fields of the login (`kind` `oauth_login`)."""
        found: dict[str, object] = {
            "token": self.token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "scopes": list(self.scopes),
            "email": self.email,
            "kind": "oauth_login",
        }
        if self.subscription_type is not None:
            found["subscription_type"] = self.subscription_type
        if self.rate_limit_tier is not None:
            found["rate_limit_tier"] = self.rate_limit_tier
        if self.ends_at is not None:
            found[LOGIN_END] = self.ends_at
        return found


def write_security(bin_dir: Path) -> Path:
    """Private `security` (0700): lookups/deletes not found, all else refused, no I/O; its path."""
    target = bin_dir / SECURITY
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(SECURITY_SCRIPT)
    return target


def screen_url(lines: Sequence[str], label: str = VISIT_LABEL) -> str | None:
    """The link of the code page: the non-empty rows after the row containing `label`.

    Empty rows directly under that row are skipped; the following non-empty rows are joined up to the next empty row
    or the input field (a narrow window wraps the link). `label` must fit in one row of the screen (the PTY is
    `pty.COLUMNS` wide), as a wrapped label is not found. None while the link is missing, or while the input field
    (`setup_token.PROMPT_LABEL`) is not yet on the screen below it: the PTY can be read in any piece size, so the
    link may be only partly drawn. `capture.UrlInvalid` when the rows are not an authorize URL."""
    rows = [line.strip() for line in lines]
    marker = next((index for index, row in enumerate(rows) if label in row), None)
    if marker is None:
        return None
    start = marker + 1
    while start < len(rows) and not rows[start]:
        start += 1
    pieces: list[str] = []
    index = start
    for row in rows[start:]:
        if not row or setup_token.PROMPT_LABEL in row:
            break
        pieces.append(row)
        index += 1
    if not pieces or not any(setup_token.PROMPT_LABEL in row for row in rows[index:]):
        return None
    url = "".join(pieces)
    if len(url) > capture.MAX_URL or not capture.URL_RE.fullmatch(url):
        raise capture.UrlInvalid
    return url


def _regular(descriptor: int) -> bool:
    info = os.fstat(descriptor)
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def _read(path: Path) -> Any:
    """The JSON of a regular file of this account (no link, at most `MAX_FILE` bytes); None when it is missing."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise LoginUnusable("token_invalid") from None
    if not _regular(descriptor):
        os.close(descriptor)
        raise LoginUnusable("token_invalid")
    with os.fdopen(descriptor, "rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise LoginUnusable("token_invalid")
    try:
        return json.loads(data)
    except ValueError:
        raise LoginUnusable("token_invalid") from None


def _label(value: object) -> str | None:
    return value if isinstance(value, str) and LABEL_RE.fullmatch(value) else None


def _email(config_dir: Path) -> str | None:
    try:
        found = _read(config_dir / ACCOUNT_FILE)
    except LoginUnusable:
        return None
    account = found.get("oauthAccount") if isinstance(found, Mapping) else None
    email = account.get("emailAddress") if isinstance(account, Mapping) else None
    return email if isinstance(email, str) and len(email) <= 254 and EMAIL_RE.fullmatch(email) else None


def expiry_text(millis: object) -> str:
    """`expiresAt` (Unix ms) as a contract time; `LoginUnusable("token_invalid")` when out of form."""
    if not isinstance(millis, int) or isinstance(millis, bool) or not 0 < millis <= MAX_EXPIRY_MS:
        raise LoginUnusable("token_invalid")
    return time_text(millis / 1000)


def login_end(told: object, now: float, *, lasts: bool = False, known: bool = False) -> str | None:
    """The end of a login as a contract time; `told` is a Unix time in ms, or with `lasts` the seconds from `now`.
    None for a value that names no end: no number, one out of form or a time that has passed. An end nearer than
    `SHORTEST_LOGIN` counts only when the record has one already (`known`): a provider that gives every refresh token a
    short life of its own would otherwise seem to end every login soon."""
    if not isinstance(told, (int, float)) or isinstance(told, bool) or not abs(told) <= MAX_EXPIRY_MS:
        return None
    end = now + told if lasts else told / 1000
    if not now < end <= MAX_EXPIRY_MS / 1000 or (not known and end < now + SHORTEST_LOGIN):
        return None
    return time_text(end)


def scopes_of(value: object) -> tuple[str, ...]:
    """Scopes as a list (the store) or a space-separated text (the token endpoint), sorted and unique."""
    items = value.split() if isinstance(value, str) else value
    if (
        not isinstance(items, list)
        or len(items) > MAX_SCOPES
        or not all(isinstance(item, str) and SCOPE_RE.fullmatch(item) for item in items)
    ):
        raise LoginUnusable("token_invalid")
    return tuple(sorted(set(items)))


def read_login(config_dir: Path, email: str | None = None) -> FullLogin:
    """The login the program stored (module docstring). With `email` - the address the mailbox automation signed in
    with - a login for which the program reports no address or another address is `token_invalid`: it is stored only
    for the account it signed in with."""
    found = _read(config_dir / STORE)
    data = found.get(STORE_KEY) if isinstance(found, Mapping) else None
    if not isinstance(data, Mapping):
        raise LoginUnusable("token_invalid")
    token, refresh = data.get("accessToken"), data.get("refreshToken")
    if not (isinstance(token, str) and TOKEN_RE.fullmatch(token)) or not (
        isinstance(refresh, str) and TOKEN_RE.fullmatch(refresh)
    ):
        raise LoginUnusable("token_invalid")
    listed = data.get("scopes")
    scopes = scopes_of(listed if isinstance(listed, list) else None)
    if not set(scopes) >= REQUIRED_SCOPES:
        raise LoginUnusable("scope_missing")
    reported = _email(config_dir)
    if email is not None and (reported is None or reported.casefold() != email.casefold()):
        raise LoginUnusable("token_invalid")
    return FullLogin(
        token=token,
        refresh_token=refresh,
        expires_at=expiry_text(data.get("expiresAt")),
        scopes=scopes,
        subscription_type=_label(data.get("subscriptionType")),
        rate_limit_tier=_label(data.get("rateLimitTier")),
        email=reported,
        ends_at=login_end(data.get("refreshTokenExpiresAt"), time.time()),
    )
