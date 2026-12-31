"""The Claude subscription (11-agent-access.md sections 8.4 and 8.5, ADR-056 section 7).

Reading the local Claude Code login is read-only: never a login, logout or refresh, never a write to the profile or
the keychain. macOS: the generic password `Claude Code-credentials` through `security find-generic-password -s ... -w`
(the program of `AGENT_PLATFORM_SECURITY`), then the credentials file; elsewhere the credentials file
(`$CLAUDE_CONFIG_DIR/.credentials.json`, else `~/.claude/.credentials.json`). Of the JSON `claudeAiOauth` only
`accessToken` and `expiresAt` (ms since the epoch) are taken; the parsed document, refresh token included, is dropped
at once and never stored, sent, logged or printed. A parse failure is `claude_login_missing` without any content.

Storing: a `claude_subscription` record (04-crypto.md section 4.4) with the body
`{"token", "email", "kind": "login_token"|"setup_token", "expires_at"?}`, encrypted under the user's newest
verified `CK` and signed by the identity as author, `PUT /v1/me/credentials/claude_subscription` with
`expected_version`. A `login_token` never replaces a `setup_token` record (nor a record the tool cannot read) unless
`replace`; a `409 version_conflict` is retried once on the re-read record.

A user without a primary record may hold the login in one of the other own records, and then it goes into that one
(`agent_platform.ownlogins`, the rule of every provider). Before the provider is asked
for the account only the same token settles that nothing is stored (`_settled`); an address is compared once the
provider was asked, because the local login's may be the one of another account. Only the record in the state that was
compared is written: when another write reached it meanwhile, the own records are read and compared again from the
start, `ownlogins.COMPARISONS` times at most, then `hub_refused` `version_conflict`. When none holds the login and the
account of one of them is not known (it does not open, or nothing names its address), `sync` stores nothing
(`own_unreadable`, which `watch` reports once), because nobody asked for a second record; `connect` and `setup-token`,
which a person asks for, create one then. The same holds when the address names several with different uses
(`own_ambiguous`), unless those that hold a `login_token`, the kind `sync` keeps up to date, have the same use: the
login goes on into them. A released record that holds a `login_token` of the address is kept up to date also beside one
that opens, holds another kind of login and has no known address; one that does not open, or another `login_token`
without a known address, holds that back, and then `own_unreadable` names the released record (`waiting`) and those
that hold it back (`unknown`), because a primary record of `connect` would leave it stale.

The address finds an own record only when it is proven to be the one of this very token: the profile endpoint named the
account and the address for the token, or the person typed the address with it (`--email` of `setup-token`). The
address of the local login is no proof (`ownlogins`), because the keychain may hold the login of another account than
the one the file names. Without the proof only the same token finds a record. `sync` then stores nothing while the user
has own records and no primary one (`own_unproven`; `waiting` names those of the local address whose login it would
renew) and asks again as for every other wait, so a short refusal of the provider ends by itself; `connect` creates the
primary record, which serves the user's own sessions alone. The same token in a record whose address nothing names gets
no address of the local login, also when the provider names the account without an address: nothing is written
(`unchanged`), because the next proven login of that address would find the record by it and take the place of another
account's login.
Several records of the address that hold a `login_token` and have the same use all get the new one, by `connect` as by
`sync` (`ownlogins.alike`): the hub refuses an account twice for a primary record alone. The answer names the further
ones in `renewed`, and in `waiting` those another write changed meanwhile or the hub refused; the next `sync` writes
these, also when the record found first holds the token already. A setup token goes into one of them, because each one
is a login of its own.

The answer names the record that holds the login, whom it serves (`use`) and the command that changes that
(`credentials.whom`), because a record that is only measured serves no session. The address the hub keeps beside a
record counts only for the record of the same signature, and a hub that does not compare the signature of the replaced
record stores nothing (`signature_hub_outdated`): else a record deleted and created again under the same ID could lose
the login of another account. A record that names no address gets one with the login: the address the provider named
for the token, else the one the hub keeps beside the record, else the one a person typed, and never the local one
(`ownlogins.into`). Until the login is stored no address the hub keeps is written over: only missing ones are
added, with the address it keeps, and another one goes with the login itself (`subscriptions.change`). `sync` writes
for that by the rule of an unchanged token below.

The address (`email`) is the account's the token belongs to: the address the profile endpoint names for the token
(`account.email`, below); without one, for a login token, the address of the local Claude Code login
(`oauthAccount.emailAddress` of `$CLAUDE_CONFIG_DIR/.claude.json`, else `~/.claude.json`; only `emailAddress` and
`accountUuid` are taken, read-only) when the endpoint refused the token or names the same account
(`accountUuid`); for a setup token, whose account the endpoint never names, the one the user gives (`--email`, required
before the program starts). Nothing is stored without an address (`login_unnamed`; ADR-1892 section 6e), and it goes
with the record sealed for the user and the user's organizations (`credentials.put_record`). `sync` writes an
unchanged token again once while the stored record has no address and the local login knows one - and only when the
profile endpoint names the account and its address, or the hub keeps the address beside an own record (a refused profile
would drop the hub's `account_ref`), else it is `unchanged` (no write in every round), and so is `connect` -, so a
record stored without it gets it on the next sync without a person acting; every new token is written with the address
read anew.

The account (HOT-39, ADR-081 section 8): when the record is about to be written, the tool reads the provider's profile
endpoint with the token (`AGENT_PLATFORM_ANTHROPIC_PROFILE_URL`, default `PROFILE_URL`; the headers, time window and
client settings of `agent_runner.quota.reader`) and sends the account it names as `account_ref`
(`agent_runner.quota.account`) beside the record. A token the endpoint refuses (`401`/`403`) is stored without it; any
other failure is `claude_account_unreadable` and nothing is stored. `watch` keeps the answer for its token and asks
again after `ASK_AGAIN_S` (`Profiles`), so a login that waits asks for nothing in every round. A setup token (`claude
setup-token`) has no profile scope and the usage endpoint refuses it as well: its account is never named, so a
setup-token copy of an organization's account is neither refused here nor recognised by a measurement - an accepted
residual risk (ADR-081 section 8). When the hub answers `409
subscription_duplicate_account` (the account is already a subscription of one of the user's organizations) the result
is `subscription_duplicate_account` and nothing is stored. `watch` reports that once and then sends nothing for that
token or that account (no profile read, no hub write) until Claude Code is signed in with another account or
`ASK_AGAIN_S` have passed: the organization may have logged that subscription out since, so the hub is asked again;
`service install` syncs once first and installs nothing for such an account.

`claude setup-token` runs the local program in a pseudo-terminal (`agent_runner.login.pty`); the program opens the
browser itself and finishes through its own localhost callback, so the user only approves. The token is read from the
program's screen (`agent_runner.login.setup_token.parse_token`) and never printed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx

from agent_platform import refusals, subaddresses
from agent_platform.account import Account
from agent_platform.credentials import Guard, ReadFirst, Told, is_email, put_record, whom
from agent_platform.errors import PlatformError
from agent_platform.ownlogins import (
    COMPARISONS,
    Held,
    Moved,
    OwnLogin,
    alike,
    holding,
    into,
    into_others,
    of_token,
    own_logins,
    token_digest,
    unknown_accounts,
    waiting,
)
from agent_platform.state import Home, keychain_available, run_security, security_program
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.login import setup_token as screen_labels
from agent_runner.login.pty import PtyProcess, SpawnFailed
from agent_runner.quota import account as accounts
from agent_runner.quota.reader import TIMEOUT_S as OAUTH_TIMEOUT_S
from agent_runner.quota.reader import headers as oauth_headers

KEYCHAIN_ITEM = "Claude Code-credentials"
KIND = "claude_subscription"
LOGIN_TOKEN = "login_token"
SETUP_TOKEN = "setup_token"
_TOKEN_RE = re.compile(r"[!-~]{1,4096}")
SETUP_TIMEOUT_S = 600.0
WATCH_INTERVAL_S = 300
ASK_AGAIN_S = 3600
"""How long `watch` keeps a refused account from the hub, counted in its rounds, before it asks once more."""
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
PROFILE_ENV = "AGENT_PLATFORM_ANTHROPIC_PROFILE_URL"
DUPLICATE = "subscription_duplicate_account"


ACCOUNT_FILE = ".claude.json"
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def credentials_file(environ: Mapping[str, str]) -> Path:
    configured = environ.get("CLAUDE_CONFIG_DIR", "")
    base = Path(configured) if configured else Path.home() / ".claude"
    return base / ".credentials.json"


def account_file(environ: Mapping[str, str]) -> Path:
    """Where Claude Code keeps the account of its login: `$CLAUDE_CONFIG_DIR/.claude.json`, else `~/.claude.json`."""
    configured = environ.get("CLAUDE_CONFIG_DIR", "")
    return (Path(configured) if configured else Path.home()) / ACCOUNT_FILE


@dataclass(frozen=True)
class LocalAccount:
    """The account of the local Claude Code login: its address and its `account_ref` (None: not known)."""

    email: str | None
    account_ref: str | None


def local_account(environ: Mapping[str, str]) -> LocalAccount:
    """`oauthAccount` of the local Claude Code login (module docstring): only `emailAddress` and `accountUuid` are
    taken; a missing or malformed file or field is not known."""
    try:
        document: Any = json.loads(account_file(environ).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return LocalAccount(None, None)
    found = document.get("oauthAccount") if isinstance(document, dict) else None
    document = None
    if not isinstance(found, dict):
        return LocalAccount(None, None)
    email, uuid = found.get("emailAddress"), found.get("accountUuid")
    uuid = uuid.lower() if isinstance(uuid, str) else None
    return LocalAccount(
        email if is_email(email) else None,
        accounts.account_ref(uuid) if uuid is not None and _UUID_RE.fullmatch(uuid) else None,
    )


def parse_login(text: str) -> tuple[str, int]:
    """`(accessToken, expiresAt)` of a Claude Code credentials document; `claude_login_missing` otherwise."""
    try:
        document: Any = json.loads(text)
        oauth = document["claudeAiOauth"]
        token, expires = oauth["accessToken"], oauth["expiresAt"]
    except Exception:
        raise PlatformError("claude_login_missing") from None
    finally:
        document = oauth = None
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise PlatformError("claude_login_missing")
    if not isinstance(expires, int) or isinstance(expires, bool) or expires <= 0:
        raise PlatformError("claude_login_missing")
    return token, expires


def read_login(environ: Mapping[str, str], platform: str = sys.platform) -> tuple[str, int]:
    """The local login: the keychain item on macOS, then the credentials file."""
    program = security_program(environ)
    if keychain_available(program, platform):
        try:
            done = run_security(program, ["find-generic-password", "-s", KEYCHAIN_ITEM, "-w"])
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is not None and done.returncode == 0:
            return parse_login(done.stdout)
    try:
        text = credentials_file(environ).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise PlatformError("claude_login_missing") from None
    return parse_login(text)


def current_login(environ: Mapping[str, str], now_ms: int) -> tuple[str, int]:
    token, expires = read_login(environ)
    if expires <= now_ms:
        raise PlatformError("claude_login_expired")
    return token, expires


def expiry_text(expires_ms: int) -> str:
    return format_time(datetime.fromtimestamp(expires_ms / 1000, UTC))


def _guard(replace: bool, only_changed: bool) -> Guard:
    """The rules of `claude connect|sync` for an existing record (module docstring)."""

    def decide(body: Mapping[str, Any], record: object, current: Mapping[str, Any] | None) -> dict[str, Any] | None:
        readable_login = current is not None and current.get("kind") == LOGIN_TOKEN
        email = None if current is None else current.get("email")
        if record is not None and not replace and body["kind"] == LOGIN_TOKEN and not readable_login:
            return {"stored": False, "reason": "setup_token_kept", "email": email}
        # the same token again: written once more only to give a stored record without an address the one the local
        # login knows now (module docstring)
        same = only_changed and current is not None and current.get("token") == body["token"]
        if same and (email is not None or body["email"] is None):
            return {"stored": False, "reason": "unchanged", "email": email}
        return None

    return decide


@dataclass(frozen=True)
class Refusal:
    """What the hub refused as a duplicate (HOT-39): a digest of the token and the account it named (None: none)."""

    token: str
    account_ref: str | None


def profile_client() -> httpx.Client:
    """The HTTP client of the profile read, with the time window and settings of every request to the provider's OAuth
    endpoints (`quota.reader`); replaced in tests, they never reach the provider."""
    return httpx.Client(timeout=OAUTH_TIMEOUT_S, follow_redirects=False, trust_env=False)


@dataclass(frozen=True)
class Named:
    """What the profile endpoint names for a token: the account's `account_ref` and its address (None: none)."""

    account_ref: str
    email: str | None


def _profile_email(document: object) -> str | None:
    account = document.get("account") if isinstance(document, dict) else None
    found = account.get("email") if isinstance(account, dict) else None
    return found if is_email(found) else None


def read_profile(environ: Mapping[str, str], token: str) -> Named | None:
    """The account behind `token` (module docstring); None when the endpoint refuses the token."""
    sent = oauth_headers(token)
    try:
        with profile_client() as client:
            response = client.get(environ.get(PROFILE_ENV) or PROFILE_URL, headers=sent)
    except httpx.HTTPError:
        raise PlatformError("claude_account_unreadable") from None
    finally:
        sent.clear()
    if response.status_code in (401, 403):
        return None
    try:
        document = response.json() if response.status_code == 200 else None
    except ValueError:
        document = None
    found = accounts.ref_of(document)
    if found is None:
        raise PlatformError("claude_account_unreadable")
    return Named(found, _profile_email(document))


class Profiles:
    """What the profile endpoint named for the newest token, a refusal included, kept by `watch` over its rounds: the
    provider is asked once per token and once more after `ASK_AGAIN_S`. A failed read is not kept."""

    def __init__(self) -> None:
        self._token = ""
        self._named: Named | None = None
        self._age = 0.0

    def passed(self, seconds: float) -> None:
        self._age += seconds

    def read(self, environ: Mapping[str, str], token: str) -> Named | None:
        digest = token_digest(token)
        if digest != self._token or self._age >= ASK_AGAIN_S:
            self._named = read_profile(environ, token)
            self._token, self._age = digest, 0.0
        return self._named


def email_of(named: Named | None, local: LocalAccount | None) -> str | None:
    """The address of the record (module docstring): the profile's; else the local login's (`local`, only for a login
    token) when the endpoint refused the token or names the same account; else None. The local one only labels a record;
    it proves nothing about the token (`_compare`)."""
    if named is not None and named.email is not None:
        return named.email
    if local is None or local.email is None:
        return None
    return local.email if named is None or named.account_ref == local.account_ref else None


class _Skipped(Exception):
    """Nothing is written (`store`), for this `reason`: the same token would be written again without an address
    (`unchanged`), an own record whose account is not known may hold the login (`OWN_UNREADABLE`), the address names
    own records and leaves open which of them holds it (`OWN_AMBIGUOUS`), or nothing proves whose login the token is
    (`OWN_UNPROVEN`); `records`: the IDs the answer names."""

    def __init__(self, reason: str, **records: list[str]) -> None:
        super().__init__()
        self.reason = reason
        self.records = records


OWN_UNREADABLE = "own_unreadable"
OWN_AMBIGUOUS = "own_ambiguous"
OWN_UNPROVEN = "own_unproven"
WAITS = (OWN_UNREADABLE, OWN_AMBIGUOUS, OWN_UNPROVEN)
"""Why `watch` stores nothing although the login is a new one, as it says it once (`_reported`)."""


def _why(result: Mapping[str, Any]) -> str:
    """What `watch` says of an answer with a reason of `WAITS`: why nothing is stored and what ends that. While a
    released record waits, `claude connect` is no advice: `sync` would write into its primary record from then on, and
    the released one would stay stale. The records are named by their IDs, never by an address."""
    connect = "`agent-platform claude connect` stores this login as a new one"
    if result["reason"] == OWN_AMBIGUOUS:
        return (
            "several of your subscriptions have the address of this login and serve different people, so it is not"
            f" clear which one it belongs to; nothing is stored until their use is the same or {connect}"
        )
    waits = result["waiting"]
    if result["reason"] == OWN_UNPROVEN:
        why = (
            "the provider did not name the account of this login, and the address in the local file of Claude Code does"
            " not prove whose login it is;"
        )
        ends = "the provider names it, which is asked again every hour; if this stays, sign in to Claude Code again"
        if not waits:
            return f"{why} nothing is stored until {ends}, or {connect}"
        return (
            f"{why} the login of your subscription {', '.join(waits)} is not renewed until {ends};"
            " `agent-platform claude connect` does not renew it"
        )
    unknown = result["unknown"]
    again = " and ".join(
        f"{item} is logged in again (`agent-platform subscriptions login --id {item}`) or removed"
        f" (`agent-platform subscriptions remove --id {item}`)"
        for item in unknown
    )
    why = f"your subscriptions that do not open here or name no account may hold this login: {', '.join(unknown)};"
    if not waits:
        return f"{why} nothing is stored until {again}, or {connect}"
    return (
        f"{why} the login of your released subscription {', '.join(waits)} is not renewed until {again};"
        " `agent-platform claude connect` does not renew it"
    )


def _kept(held: OwnLogin, login: Mapping[str, Any], replace: bool) -> dict[str, Any] | None:
    """The answer when a login token would replace another kind of login, which it does only with `replace`."""
    if replace or login["kind"] != LOGIN_TOKEN or held.kind == LOGIN_TOKEN:
        return None
    answer = {"stored": False, "reason": "setup_token_kept", "email": held.address}
    return {**answer, **whom(held.id, held.use)}


def _settled(
    logins: list[OwnLogin], login: Mapping[str, Any], *, replace: bool, only_changed: bool
) -> dict[str, Any] | None:
    """The answer when the own record of the same token settles, before the provider is asked for the account, that
    nothing is stored: the token is unchanged (as in `_guard`), or it stands there as another kind of login. The
    address of the local login settles nothing here: it may be the one of another account than the token's. An unchanged
    token settles nothing while another record of its address still waits for it (`alike`)."""
    token = str(login["token"])
    held = of_token(logins, token)
    if held is None:
        return None
    stale = alike(logins, held, held.address, token=token, renews=LOGIN_TOKEN)
    if only_changed and not stale and (held.email is not None or login["email"] is None):
        return {"stored": False, "reason": "unchanged", "email": held.address, **whom(held.id, held.use)}
    return _kept(held, login, replace)


def _into(account: Account, kind: str, held: Held, login: Mapping[str, Any], *, replace: bool) -> dict[str, Any] | None:
    """`ownlogins.into`, unless a login token would replace another kind of login (`_kept`)."""
    return _kept(held.login, login, replace) or into(
        account, kind, held.login, login, verified=held.verified, typed=held.typed
    )


def _unchanged(own: list[OwnLogin], token: str) -> _Skipped:
    """Nothing is written over the record that holds `token` already, and nothing proves whose login it is: unchanged,
    unless another record of its address waits for it (`alike`)."""
    held = of_token(own, token)
    stale = [] if held is None else alike(own, held, held.address, token=token, renews=LOGIN_TOKEN)
    return _Skipped(OWN_UNPROVEN, waiting=[item.id for item in stale]) if stale else _Skipped("unchanged")


def _held(
    own: list[OwnLogin], held: OwnLogin, login: Mapping[str, Any], *, verified: bool, typed: bool, only_changed: bool
) -> Held:
    """The own records `login` goes into: `held`, which `holding` found, and with a proven address every other one like
    it (`alike`). With `only_changed` a record that holds the token and names its address is not written again; when no
    other one waits either, `_Skipped`."""
    proven = verified or typed
    token, renewed = str(login["token"]), login["kind"] == LOGIN_TOKEN and proven
    others = alike(own, held, login["email"], token=token, renews=LOGIN_TOKEN) if renewed else []
    if not only_changed or held.token != token_digest(token) or held.email is None:
        return Held(held, verified=verified, typed=typed, others=others)
    if others:
        return Held(others[0], verified=verified, typed=typed, others=others[1:])
    raise _Skipped("unchanged") if proven else _unchanged(own, token)


def _none_may_hold_it(own: list[OwnLogin], closed: list[str], email: str, *, unclear: bool, proven: bool) -> None:
    """`_Skipped` with a reason of `WAITS` while one of the own records may hold the login that none of them takes,
    because nobody asked for a second one; `unclear` as `ownlogins.holding` answers it, `proven` as it takes it: without
    that every own record may be the one of the login, whatever address it has."""
    if not proven and (own or closed):
        raise _Skipped(OWN_UNPROVEN, waiting=waiting(own, email, LOGIN_TOKEN, private=True))
    waits = waiting(own, email, LOGIN_TOKEN)
    # what holds a released login token back; without one, what may hold the login a new record would take
    unknown = unknown_accounts(own, closed, LOGIN_TOKEN if waits else None)
    if unknown:
        raise _Skipped(OWN_UNREADABLE, unknown=unknown, waiting=waits)
    if unclear:
        raise _Skipped(OWN_AMBIGUOUS)


def _compare(
    own: list[OwnLogin],
    closed: list[str],
    login: Mapping[str, Any],
    *,
    found: Named | None,
    typed: bool,
    only_changed: bool,
) -> None:
    """`Held` when own records take `login`, which names its address by now, `_Skipped` when nothing is written; else
    it becomes the primary record. Whose login the token is says the provider, for this token (`found`), or the person
    who typed the address with it (`typed`); the local file does not, because it may be the one of another account. A
    record that holds the token and has no address gets none of the file either, also when the provider named the
    account alone (`ownlogins.into`)."""
    email = str(login["email"])
    verified = found is not None and found.email is not None
    proven = verified or typed
    renews = LOGIN_TOKEN if only_changed else None
    holder, unclear = holding(own, login, email, closed=closed, proven=proven, renews=renews)
    if holder is not None:
        raise _held(own, holder, login, verified=verified, typed=typed, only_changed=only_changed)
    if only_changed:
        _none_may_hold_it(own, closed, email, unclear=unclear, proven=proven)


def _nothing_stored(skipped: _Skipped, holder: OwnLogin | None, told: Told) -> dict[str, Any]:
    """The answer of a `_Skipped` write. An unchanged token names the record that holds it, whom it serves and the
    command that changes that (`credentials.whom`), as every other answer about it: the own record `holder`, else the
    primary one (`told`). With a reason of `WAITS` no record is known to hold the login, so none is named as such;
    `OWN_UNREADABLE` names those that hold the login back (`unknown`) and the released ones it would renew
    (`waiting`), `OWN_UNPROVEN` every one it would renew."""
    reason = skipped.reason
    if reason != "unchanged":
        return {"stored": False, "reason": reason, "email": None, **skipped.records}
    if holder is None:
        return {"stored": False, "reason": reason, **told.answer()}
    return {"stored": False, "reason": reason, "email": holder.address, **whom(holder.id, holder.use)}


def _duplicate(token: str, account_ref: str | None) -> PlatformError:
    error = PlatformError(DUPLICATE)
    error.detail["refusal"] = Refusal(token_digest(token), account_ref)
    return error


def store(
    account: Account,
    body: dict[str, Any],
    environ: Mapping[str, str],
    *,
    replace: bool,
    only_changed: bool = False,
    refused: Refusal | None = None,
    local: LocalAccount | None = None,
    given: str | None = None,
    profiles: Profiles | None = None,
) -> dict[str, Any]:
    """Write the record with the account behind its token and that account's address (module docstring; `local`: the
    local login a login token was read from, `given`: the address the caller named for a setup token, `profiles`: the
    provider's answers `watch` keeps); nothing is stored without an address (`login_unnamed`);
    `subscription_duplicate_account` when the hub refuses the account, or when it is the account of `refused` (then the
    hub is not asked). Without a primary record a login one of the user's own records holds goes into that one
    (`_into`), compared again when that one changed meanwhile, and a login token into every other one like it
    (`ownlogins.into_others`). The answer names the record that holds the login and
    whom it serves, the primary one's by the body this write sealed (`credentials.Told`); so does the
    `addresses_incomplete` of a login that is stored while its address is still due for an organization
    (`subaddresses.add_stored`), whose `next` is the command that stores it."""
    kind, token = KIND, str(body["token"])
    named: list[str | None] = []
    rules = _guard(replace, only_changed)
    own: list[OwnLogin] = []
    fresh = uuid7()  # the ID of the record when none is stored
    # `first`: every comparison writes over the one record the first of them read
    refill, closed, told, first = [False], list[str](), Told(), ReadFirst()

    def guard(new: Mapping[str, Any], record: object, current: Mapping[str, Any] | None) -> dict[str, Any] | None:
        own[:], closed[:] = [], []
        if record is None:
            own[:], closed[:] = own_logins(account, kind)
            settled = _settled(own, new, replace=replace, only_changed=only_changed)
            # the same token is left only when its record names no address and the local login knows one (`_settled`)
            refill[:] = [only_changed and any(item.token == token_digest(token) for item in own)]
            return settled
        skipped = rules(new, record, current)
        # the same token passed the guard only to get an address (`_guard`): written only when it gets a proven one
        same = skipped is None and current is not None and current.get("token") == token
        nameless = current is not None and current.get("email") is None
        refill[:] = [same and (only_changed or (nameless and given is None))]
        return skipped

    def fields() -> dict[str, Any]:
        found = read_profile(environ, token) if profiles is None else profiles.read(environ, token)
        ref = None if found is None else found.account_ref
        named.append(ref)
        if refused is not None and ref is not None and ref == refused.account_ref:
            raise _duplicate(token, ref)
        email = email_of(found, local) or given
        # a refill writes only with an address and only while the profile names the account: a refused profile would
        # write the version without `account_ref` and drop the hub's naming of the account (HOT-39). The primary record
        # gets the profile's address alone: once its owner releases it, a login finds it by its address. For an own
        # record `ownlogins.into` decides, which knows the address the hub keeps beside it
        if refill[0] and (email is None or found is None or (not own and found.email is None)):
            raise _unchanged(own, token)
        if email is None:  # no subscription is stored without its address (ADR-1892 section 6e)
            raise PlatformError("invalid_argument", reason="login_unnamed")
        # asked for right before the body is sealed (`credentials.put_record`): the address goes into this version
        body["email"] = email
        _compare(own, closed, body, found=found, typed=given is not None, only_changed=only_changed)
        return {} if ref is None else {"account_ref": ref}

    for _attempt in range(COMPARISONS):
        try:
            result = put_record(account, kind, body, guard, fields, new_id=fresh, first=first, told=told)
        except _Skipped as skipped:
            return _nothing_stored(skipped, of_token(own, token), told)
        except Moved:
            continue
        except Held as held:
            written = _into(account, kind, held, body, replace=replace)
            if written is None:
                continue
            return into_others(account, kind, held.others, body, written, verified=held.verified)
        except PlatformError as error:
            told.add_incomplete(error)
            if error.fields.get("hub_error") != DUPLICATE:
                raise
            raise _duplicate(token, named[-1]) from None
        # an answer about one of the own records names that one already
        return {**told.answer(), **result}
    raise PlatformError("hub_refused", hub_error="version_conflict")


def login_body(token: str, expires_ms: int, email: str | None = None) -> dict[str, Any]:
    return {"token": token, "email": email, "kind": LOGIN_TOKEN, "expires_at": expiry_text(expires_ms)}


def connect(
    account: Account,
    environ: Mapping[str, str],
    *,
    replace: bool,
    only_changed: bool,
    refused: Refusal | None = None,
    profiles: Profiles | None = None,
) -> dict[str, Any]:
    token, expires = current_login(environ, int(time.time() * 1000))
    if refused is not None and token_digest(token) == refused.token:
        raise _duplicate(token, refused.account_ref)  # the same token again: neither the provider nor the hub is asked
    local = local_account(environ)
    body = login_body(token, expires, local.email)
    login = {"kind": LOGIN_TOKEN, "expires_at": expiry_text(expires)}
    try:
        result = store(
            account,
            body,
            environ,
            replace=replace,
            only_changed=only_changed,
            refused=refused,
            local=local,
            profiles=profiles,
        )
    except PlatformError as error:
        subaddresses.add_stored(error, **login)
        raise
    return {**result, **login}


def preflight(account: Account, environ: Mapping[str, str]) -> None:
    """`service install` syncs once first: an account that is an organization's subscription installs nothing; any
    other failure installs the service, which tries again, and is named: the login is not stored yet."""
    try:
        connect(account, environ, replace=False, only_changed=True)
    except PlatformError as error:
        if error.code == DUPLICATE:
            raise
        refusals.refuse("first_sync", error)


def _reported(result: Mapping[str, Any], reported: str | None) -> str | None:
    """Says once on stderr that a login waits because it is not known which own record holds it, or whose it is
    (`WAITS`, `_why`), and once more when the records it names change; what it said while that is the state."""
    reason = result.get("reason")
    if reason not in WAITS:
        return None
    said = f"agent-platform: claude sync waits ({reason}): {_why(result)}"
    if said != reported:
        print(said, file=sys.stderr)
    return said


def _sync_failed(error: PlatformError) -> bool:
    """Says on stderr why a round of `watch` failed; whether the login is stored all the same, because only its address
    is still due for an organization (`addresses_incomplete`)."""
    if not subaddresses.add_stored(error):
        reason = f" ({error.fields['reason']})" if "reason" in error.fields else ""
        print(f"agent-platform: claude sync failed: {error.code}{reason}", file=sys.stderr)
        return False
    entries = cast(list[dict[str, Any]], error.fields[subaddresses.INCOMPLETE])
    count, causes = sum(len(item["orgs"]) for item in entries), ", ".join(str(item["cause"]) for item in entries)
    print(
        f"agent-platform: claude sync stored the login; only its address is still due for {count} of your"
        f" organizations ({causes}): `agent-platform subscriptions addresses` stores it",
        file=sys.stderr,
    )
    return True


@refusals.apart()  # every round says its own failure on stderr
def watch(
    open_account: Callable[[], Account],
    environ: Mapping[str, str],
    *,
    interval: float,
    iterations: int | None,
    upkeep: Callable[[Account], object],
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """`sync` every `interval` seconds, each round after `upkeep` (the browser's jobs, `upkeep.sync`); failures other
    than a lost pairing are reported on stderr (codes only); a login stored while only its address is still due counts
    as stored (`_sync_failed`). An account the hub refused as a duplicate is reported
    once; then that token and that account are sent again only after `ASK_AGAIN_S` (module docstring). A reason of
    `WAITS` is reported once as well (`_reported`), and the provider is not asked in every round (`Profiles`)."""
    runs = stored = asked = 0
    refused: Refusal | None = None
    reported: str | None = None
    profiles = Profiles()
    while iterations is None or runs < iterations:
        if runs:
            (sleep or time.sleep)(interval)
            profiles.passed(interval)
        runs += 1
        known = refused if (runs - asked) * interval < ASK_AGAIN_S else None
        try:
            account = open_account()
            try:
                upkeep(account)
                result = connect(account, environ, replace=False, only_changed=True, refused=known, profiles=profiles)
            finally:
                account.close()
            stored += 1 if result["stored"] else 0
            reported = _reported(result, reported)
            refused = None
        except PlatformError as error:
            if error.code in ("agent_revoked", "not_paired", "state_damaged"):
                raise
            if error.code != DUPLICATE:
                if _sync_failed(error):
                    stored, reported, refused = stored + 1, None, None
                continue
            found = error.detail["refusal"]
            assert isinstance(found, Refusal)
            if known is None or found.account_ref != known.account_ref:
                asked = runs  # the hub refused it in this round
            if refused is None or found.account_ref != refused.account_ref:
                print(
                    f"agent-platform: claude sync stopped ({DUPLICATE}): the account of this computer's Claude Code is"
                    " already a subscription of one of your organizations; nothing is stored until Claude Code is"
                    " signed in with another account or the organization no longer uses this one",
                    file=sys.stderr,
                )
            refused = found
    return {"runs": runs, "stored": stored, **({"duplicate": True} if refused is not None else {})}


# --- background service ---

LAUNCHD_LABEL = "swiss.dfx.agent-platform.claude-sync"
SYSTEMD_UNIT = "agent-platform-claude-sync.service"
PASSED_ENV = ("AGENT_PLATFORM_HOME", "AGENT_PLATFORM_SECURITY", "CLAUDE_CONFIG_DIR")


def service_path(environ: Mapping[str, str], platform: str = sys.platform) -> Path:
    """The user-level service file (`AGENT_PLATFORM_SERVICE_DIR` overrides the directory)."""
    configured = environ.get("AGENT_PLATFORM_SERVICE_DIR", "")
    if platform == "darwin":
        base = Path(configured) if configured else Path.home() / "Library" / "LaunchAgents"
        return base / f"{LAUNCHD_LABEL}.plist"
    base = Path(configured) if configured else Path.home() / ".config" / "systemd" / "user"
    return base / SYSTEMD_UNIT


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def service_text(environ: Mapping[str, str], interval: int, platform: str = sys.platform) -> str:
    argv = [sys.executable, "-m", "agent_platform", "claude", "watch", "--interval", str(interval)]
    env = {name: environ[name] for name in PASSED_ENV if environ.get(name)}
    if platform == "darwin":
        args = "".join(f"<string>{_xml(arg)}</string>" for arg in argv)
        variables = "".join(f"<key>{name}</key><string>{_xml(value)}</string>" for name, value in env.items())
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>'
            f"<key>Label</key><string>{LAUNCHD_LABEL}</string>"
            f"<key>ProgramArguments</key><array>{args}</array>"
            f"<key>EnvironmentVariables</key><dict>{variables}</dict>"
            "<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>"
            "</dict></plist>\n"
        )
    quoted = " ".join(json.dumps(arg) for arg in argv)
    lines = ["[Unit]", "Description=agent-platform: keep the Claude login of this computer current", "", "[Service]"]
    lines += [f"Environment={json.dumps(f'{name}={value}')}" for name, value in env.items()]
    lines += [f"ExecStart={quoted}", "Restart=always", "RestartSec=60", "", "[Install]", "WantedBy=default.target"]
    return "\n".join(lines) + "\n"


def load_command(path: Path, install: bool, platform: str = sys.platform) -> list[str]:
    if platform == "darwin":
        domain = f"gui/{os.getuid()}"
        return ["launchctl", "bootstrap", domain, str(path)] if install else ["launchctl", "bootout", domain, str(path)]
    action = ["enable", "--now"] if install else ["disable", "--now"]
    return ["systemctl", "--user", *action, path.name]


def run_loader(argv: list[str]) -> bool:
    """Load or unload the service (replaced in tests: services are never loaded there)."""
    try:
        return subprocess.run(argv, capture_output=True, check=False, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def install_service(environ: Mapping[str, str], interval: int, load: bool) -> dict[str, Any]:
    path = service_path(environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(service_text(environ, interval), encoding="utf-8")
    loaded = run_loader(load_command(path, True)) if load else False
    return {"path": str(path), "loaded": loaded}


def remove_service(environ: Mapping[str, str], load: bool) -> dict[str, Any]:
    path = service_path(environ)
    unloaded = run_loader(load_command(path, False)) if load and path.exists() else False
    existed = path.exists()
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    return {"path": str(path), "removed": existed, "unloaded": unloaded}


# --- setup token ---


def claude_program(environ: Mapping[str, str]) -> str:
    configured = environ.get("AGENT_PLATFORM_CLAUDE", "")
    found = configured or shutil.which("claude", path=environ.get("PATH"))
    if not found or not os.access(found, os.X_OK):
        raise PlatformError("claude_cli_missing")
    return found


async def _run_setup_token(program: str, environ: Mapping[str, str], cwd: Path, timeout: float) -> str:
    try:
        process = PtyProcess.spawn([program, "setup-token"], environ, cwd)
    except SpawnFailed:
        raise PlatformError("claude_cli_missing") from None
    deadline = process.loop.time() + timeout
    try:
        while True:
            lines = process.screen.lines()
            token = screen_labels.parse_token(lines)
            if token is not None:
                return token
            if screen_labels.shown(lines, screen_labels.ERROR_LABEL) or process.eof:
                raise PlatformError("setup_token_failed")
            remaining = deadline - process.loop.time()
            if remaining <= 0:
                raise PlatformError("setup_token_failed")
            await process.wait_change(min(remaining, 1.0))
    finally:
        process.kill()


def store_token(
    account: Account, environ: Mapping[str, str], email: str | None, token: Callable[[], str]
) -> dict[str, Any]:
    """Store a long-lived token, made here (`setup_token`) or entered by hand (`credentials set-subscription`): nothing
    names the account of such a token (module docstring), so `email` is asked for before `token` gets it."""
    if email is None or not is_email(email):
        raise PlatformError("invalid_argument", reason="email_required" if email is None else "email")
    body = {"token": token(), "email": email, "kind": SETUP_TOKEN}
    return store(account, body, environ, replace=True, given=email)


def setup_token(account: Account, environ: Mapping[str, str], home: Home, email: str | None) -> dict[str, Any]:
    """`claude setup-token --email <address>` (`store_token`)."""

    def made() -> str:
        program = claude_program(environ)
        print("agent-platform: `claude setup-token` opens a page; the user clicks Authorize there", file=sys.stderr)
        home.ensure_dir()
        return asyncio.run(_run_setup_token(program, environ, home.path, SETUP_TIMEOUT_S))

    try:
        result = store_token(account, environ, email, made)
    except PlatformError as error:
        subaddresses.add_stored(error, kind=SETUP_TOKEN)
        raise
    return {**result, "kind": SETUP_TOKEN}
