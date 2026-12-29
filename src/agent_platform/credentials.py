"""Credential records of the user (04-crypto.md section 4.4, 03-api.md section 4.8, 11-agent-access.md section 8.3).

`KINDS` and `valid_body` are the one copy of the body checks (`contracts/credentials/<kind>.json`, as the web's
`credentials/records.ts` checks them) that `credentials list`, `github status` and the credential-key rotation use.

A record is written as the user: encrypted under the user's newest verified `CK` (self-wraps signed by the identity
only), signed by the identity as author, `PUT /v1/me/credentials/{kind}` with `expected_version` (the stored version;
0 for a new record, which keeps the record ID of the stored one). A stored record is read back only when its author is
the user, the actor or another active agent of the user (ADR-432) - for the kind `telegram_bot` also a device
entitled to the user's `CK`, which writes the record's next version when it links a Telegram account (ADR-706 section
3; ADR-082 section 9.14 admits no device here for any other kind) - and its signature verifies under that key; its
body is opened with the `CK` epoch of its header. A `guard` may decide from the stored record not to write; a `409
version_conflict` is retried once on the re-read record, only while it is the record that was read first
(`ReadFirst`) - a subscription only while it is that one's state or a later version of it, else
`subscription_replaced`. For another one the hub names its ID instead, whatever its version, and only a caller whose
guard judges the record tries again (`put_record`, `judges_record`).
A stored version that a former agent of the user wrote (replaced or disconnected, `Account.former_agents`) is not
written over: the write is refused (`author_not_writer`) - the rotation re-signs such a primary record (ADR-082 section
9.5) - so no field the guard keeps is lost.
A subscription (`subaddresses.KINDS`) is written only with the address of its account, sealed for the user and for the
organizations the user is a member of (`subaddresses.address_fields`, ADR-1892 section 6e); a body that names none is
refused before anything is sent (`email_required`). A new login keeps the name, the note, the use and the mailbox of
the record it replaces (`KEPT`), names its owner when it has a name or a note and serves them (`said_use`), and
is signed no earlier than that one (`sublist.signed_at`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from agent_platform import subaddresses, sublist
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import body_json, parse_json, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.github.app_form import app_of, is_app
from agent_runner.telegram.forms import BOT_KIND, MAX_ACCOUNTS, MAX_BOT_ID, TOKEN_PATTERN

KINDS = (
    "github",
    "anthropic_api_key",
    "claude_subscription",
    "mailbox",
    "dfx_debug",
    "personal_rules",
    "kas",
    "cloudflare_pages",
    BOT_KIND,
    "openai_api_key",
    "openai_subscription",
    "orchestrator_mission",
    "orchestrator_repositories",
    "orchestrator_instructions",
    "orchestrator_state",
)
RULES_MAX_CHARS = 20000
"""The `text` bound of `contracts/credentials/personal_rules.json` (ADR-344)."""
MISSION_MAX_CHARS = 20000
STATE_MAX_CHARS = 40000
INSTRUCTION_MAX_CHARS = 4000
MAX_REPOSITORIES = 200
MAX_INSTRUCTIONS = 100
"""The bounds of the mission of the user's orchestrators (`contracts/credentials/orchestrator_*.json`)."""
REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
LOGIN_RE = re.compile(r"[A-Za-z0-9-]{1,39}")
EMAIL_RE = re.compile(r"[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}")
PRINTABLE_RE = re.compile(r"[!-~]{1,4096}")
HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}")
IMAP_USER_RE = re.compile(r"[ -~]{1,256}")
SCOPE_RE = re.compile(r"[a-z0-9:_-]{1,64}")
NAME_RE = re.compile(r"[ -;=?-~]{1,255}")
MAILBOX_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MAILBOX_FIELDS = frozenset({"imap_host", "imap_port", "imap_user", "email"})
MAILBOX_KEYS = MAILBOX_FIELDS | {"imap_password"}
"""Exactly the fields of a subscription's own mailbox (`mailbox` of both subscription contracts)."""
SMTP_FIELDS = frozenset({"smtp_host", "smtp_port", "smtp_saves_sent"})
"""The SMTP server of `mail.send` (ADR-904 stage S2a), only in a body with an IMAP password."""
MAILBOX_OPTIONAL = frozenset({"name", "purpose", "use", "imap_password", "oauth"}) | SMTP_FIELDS
MAX_PURPOSE = 500
MAX_RELEASES = 50
SEED_RE = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
SSH_PUBLIC_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}( [!-~]{1,64})?")
SOURCES = ("device_flow", "token", "operator")
"""How a GitHub connection was made: the GitHub App's device flow, an existing token (KOR-25) or the operator's token
stored as an organization's account (KOR-47); records written before carry no `source` and came from the device
flow."""
GITHUB_OPTIONAL = frozenset({"source", "name", "signing_key", "use"})

Guard = Callable[[Mapping[str, Any], object, Mapping[str, Any] | None], dict[str, Any] | None]
"""`guard(new body, stored record or None, stored body or None)`: a result to return instead of writing, or None."""
Fields = Callable[[], Mapping[str, Any]]
"""Further plaintext fields of the `PUT` body, asked for only when the record is written (`account_ref`, HOT-39)."""


# --- bodies ---


def _text(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def is_email(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 254 and _text(value, EMAIL_RE)


def _time(value: object) -> bool:
    try:
        parse_time(value)
    except CryptoError:
        return False
    return True


def _count(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def valid_scopes(value: object) -> bool:
    """At most 64 scopes of the contract's form."""
    return isinstance(value, list) and len(value) <= 64 and all(_text(scope, SCOPE_RE) for scope in value)


def _signing_key(value: object) -> bool:
    """The identity's own SSH signing key (`signing_key` of `contracts/credentials/github.json`, ADR-078 section 5)."""
    return (
        isinstance(value, dict)
        and {"alg", "seed", "public"} <= set(value) <= {"alg", "seed", "public", "github_key_id"}
        and value["alg"] == "ssh-ed25519"
        and _text(value["seed"], SEED_RE)
        and _text(value["public"], SSH_PUBLIC_RE)
        and ("github_key_id" not in value or _count(value["github_key_id"], 1, 2**53 - 1))
    )


MINTED = ("ghu_", "gho_")
"""Prefixes of the tokens a device flow mints (GitHub App user token, OAuth App token; KOR-65)."""


def revocable(body: dict[str, Any]) -> bool:
    """Whether the devices revoke the token of a `github` body at GitHub when it is removed: a token the device flow
    minted (`source` device flow and a prefix of `MINTED`). The one rule of `github status`, `github accounts` and
    the web (`isRevocable`); KOR-67. A body of a GitHub App (ADR-681) holds no token: never."""
    return body.get("source", SOURCES[0]) == SOURCES[0] and str(body["token"]).startswith(MINTED)


APP_FIELDS = frozenset({"source", "login", "user_id", "scopes", "created_at", "app"})
"""The required fields of the App form of a `github` body (ADR-681); `name` is optional."""


def valid_github_app(body: dict[str, Any]) -> bool:
    """A `github` body in the App form (`contracts/credentials/github.json#/$defs/app_form`, ADR-681): the App itself
    as the runner reads it (`agent_runner.github.app.app_of`), no scopes, the creation time and the optional name."""
    return (
        set(body) - {"name"} == APP_FIELDS
        and body["scopes"] == []
        and ("name" not in body or _text(body["name"], NAME_RE))
        and _time(body["created_at"])
        and app_of(body) is not None
    )


def valid_github(body: dict[str, Any]) -> bool:
    """A `github` body (one GitHub identity, ADR-078): the token form, where `source`, `name`, `signing_key` and the
    release `use` (ADR-636) are optional, or the App form of a company account (`valid_github_app`, ADR-681; a company
    record is never released, so it has no `use`)."""
    if is_app(body):
        return valid_github_app(body)
    return (
        set(body) - GITHUB_OPTIONAL == {"token", "login", "user_id", "scopes", "created_at"}
        and _text(body["token"], PRINTABLE_RE)
        and _text(body["login"], LOGIN_RE)
        and _count(body["user_id"], 1, 2**53 - 1)
        and valid_scopes(body["scopes"])
        and body.get("source", SOURCES[0]) in SOURCES
        and ("name" not in body or _text(body["name"], NAME_RE))
        and ("signing_key" not in body or _signing_key(body["signing_key"]))
        and ("use" not in body or valid_release(body["use"]))
        and _time(body["created_at"])
    )


def valid_release(value: object) -> bool:
    """`use` of a mailbox, debug sign-in or GitHub body: `{wgs}`, distinct workgroup IDs (ADR-099 section 3,
    ADR-110, ADR-636)."""
    if not isinstance(value, dict) or set(value) != {"wgs"}:
        return False
    wgs = value["wgs"]
    return (
        isinstance(wgs, list)
        and len(wgs) <= MAX_RELEASES
        and all(is_uuid7(wg) for wg in wgs)
        and len(set(wgs)) == len(wgs)
    )


TOKEN_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[!-~]{0,1024})?")
OAUTH_TEXT_RE = re.compile(r"[!-~]{1,512}")
OAUTH_SCOPE_RE = re.compile(r"[!-~]([ -~]{0,1022}[!-~])?")
OAUTH_FIELDS = frozenset({"token_url", "client_id", "refresh_token"})
OAUTH_OPTIONAL = frozenset({"client_secret", "scope", "authorize_url", "provider"})
OAUTH_PROVIDERS = ("microsoft", "google")
"""`oauth.provider`: the preset of `mailbox signin --provider` the mailbox was signed in with (`mailsignin`)."""


def valid_oauth(value: object) -> bool:
    """`oauth` of a mailbox body: the provider's own sign-in (`contracts/credentials/mailbox.json`, ADR-904 S2c)."""
    return (
        isinstance(value, dict)
        and OAUTH_FIELDS <= set(value) <= OAUTH_FIELDS | OAUTH_OPTIONAL
        and _text(value["token_url"], TOKEN_URL_RE)
        and _text(value["client_id"], OAUTH_TEXT_RE)
        and _text(value["refresh_token"], PRINTABLE_RE)
        and ("client_secret" not in value or _text(value["client_secret"], OAUTH_TEXT_RE))
        and ("scope" not in value or _text(value["scope"], OAUTH_SCOPE_RE))
        and ("authorize_url" not in value or _text(value["authorize_url"], TOKEN_URL_RE))
        and value.get("provider", OAUTH_PROVIDERS[0]) in OAUTH_PROVIDERS
    )


def _sign_in(body: dict[str, Any]) -> bool:
    """Exactly one of `imap_password` and `oauth`, in its form."""
    if ("imap_password" in body) == ("oauth" in body):
        return False
    if "oauth" in body:
        return valid_oauth(body["oauth"])
    password = body["imap_password"]
    return isinstance(password, str) and 1 <= len(password) <= 1024


def valid_mailbox(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/mailbox.json`; `name`, `purpose` and `use` are optional (ADR-099 section 2), and
    the sign-in is an IMAP password or the provider's own (`oauth`, ADR-904 stage S2c); a body with an IMAP password may
    name the SMTP server of `mail.send` (`smtp_host`, `smtp_port`) and `smtp_saves_sent` (ADR-904 stage S2a), whose
    sign-in is that password, so a body with `oauth` names none."""
    purpose = body.get("purpose", "-")
    return (
        MAILBOX_FIELDS <= set(body) <= MAILBOX_FIELDS | MAILBOX_OPTIONAL
        and _text(body["imap_host"], HOST_RE)
        and _count(body["imap_port"], 1, 65535)
        and _text(body["imap_user"], IMAP_USER_RE)
        and _sign_in(body)
        and is_email(body["email"])
        and ("name" not in body or _text(body["name"], MAILBOX_NAME_RE))
        and isinstance(purpose, str)
        and 1 <= len(purpose) <= MAX_PURPOSE
        and ("use" not in body or valid_release(body["use"]))
        and ("smtp_host" not in body or _text(body["smtp_host"], HOST_RE))
        and ("smtp_port" not in body or _count(body["smtp_port"], 1, 65535))
        and isinstance(body.get("smtp_saves_sent", False), bool)
        and ("oauth" not in body or not SMTP_FIELDS & set(body))
    )


DFX_DEBUG_FIELDS = frozenset({"address", "signature", "api_url"})
API_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~-]{1,64}){0,8}")
WALLET_RE = re.compile(r"[!-~]{1,256}")


def valid_dfx_debug(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/dfx_debug.json` (ADR-110 section 2): the debug sign-in and its release."""
    return (
        DFX_DEBUG_FIELDS <= set(body) <= DFX_DEBUG_FIELDS | {"use"}
        and _text(body["address"], WALLET_RE)
        and _text(body["signature"], PRINTABLE_RE)
        and _text(body["api_url"], API_URL_RE)
        and ("use" not in body or valid_release(body["use"]))
    )


KAS_LOGIN_RE = re.compile(r"[a-z0-9]{1,32}")
"""A KAS login (`contracts/credentials/kas.json`), the name of the account at the mail provider (`w0…`)."""


KAS_FIELDS = frozenset({"login", "password"})
TAKEOVER_FIELDS = frozenset({"by", "run", "until"})
"""The reservation of `subscriptions mailbox --from-kas` in the organization's `kas` record (`kas_mailbox`): who holds
it (`by`, a principal ID), the run (`run`, a UUIDv7 of that run) and when it ends (`until`, a time of the record's
form); no secret."""


def valid_takeover(value: object) -> bool:
    """The optional field `takeover` of `contracts/credentials/kas.json` (`TAKEOVER_FIELDS`)."""
    if not isinstance(value, dict) or set(value) != TAKEOVER_FIELDS:
        return False
    if not all(isinstance(value[key], str) and is_uuid7(value[key]) for key in ("by", "run")):
        return False
    try:
        parse_time(value["until"])
    except (CryptoError, TypeError, ValueError):
        return False
    return True


def valid_kas(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/kas.json`: the login of a KAS account and its password, and optionally the
    reservation of a running takeover (`takeover`, `valid_takeover`)."""
    password = body.get("password")
    fields = set(body)
    return (
        (fields == KAS_FIELDS or (fields == KAS_FIELDS | {"takeover"} and valid_takeover(body["takeover"])))
        and _text(body["login"], KAS_LOGIN_RE)
        and isinstance(password, str)
        and 1 <= len(password) <= 1024
    )


TELEGRAM_TOKEN_RE = re.compile(TOKEN_PATTERN)
"""A Telegram bot token (`contracts/credentials/telegram_bot.json`): the bot's numeric ID, a colon, the secret part."""
TELEGRAM_USERNAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{4,31}")
TELEGRAM_FIELDS = frozenset({"token", "bot_id", "bot_username", "accounts", "notice_confirmed_at"})
TELEGRAM_ACCOUNT_FIELDS = frozenset({"user_id", "chat_id", "linked_at"})
MAX_TELEGRAM_ACCOUNTS = MAX_ACCOUNTS
"""The `accounts` bound of `contracts/credentials/telegram_bot.json` (ADR-706)."""


def _telegram_account(value: object) -> bool:
    """One linked account `{user_id, chat_id, linked_at}` of a `telegram_bot` body."""
    return (
        isinstance(value, dict)
        and set(value) == TELEGRAM_ACCOUNT_FIELDS
        and _count(value["user_id"], 1, 2**53 - 1)
        and _count(value["chat_id"], 1, 2**53 - 1)
        and _time(value["linked_at"])
    )


def valid_telegram_bot(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/telegram_bot.json` (ADR-706) with the two rules its schema cannot state: the
    `bot_id` is the number before the colon of the token, and no Telegram account is linked twice."""
    if set(body) != TELEGRAM_FIELDS:
        return False
    token, accounts, username = body["token"], body["accounts"], body["bot_username"]
    match = TELEGRAM_TOKEN_RE.fullmatch(token) if isinstance(token, str) else None
    return (
        match is not None
        and _count(body["bot_id"], 1, MAX_BOT_ID)
        and int(match.group(1)) == body["bot_id"]  # the number, as the contract and the runner: leading zeros too
        and (username is None or _text(username, TELEGRAM_USERNAME_RE))
        and isinstance(accounts, list)
        and len(accounts) <= MAX_TELEGRAM_ACCOUNTS
        and all(_telegram_account(account) for account in accounts)
        and len({account["user_id"] for account in accounts}) == len(accounts)
        and _time(body["notice_confirmed_at"])
    )


PAGES_FIELDS = frozenset({"api_token", "account_id", "projects"})
ACCOUNT_RE = re.compile(r"[0-9a-f]{32}")
PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,57}")
MAX_PROJECTS = 50


def valid_projects(value: object) -> bool:
    """`projects` of a `cloudflare_pages` body: 1 to `MAX_PROJECTS` distinct Pages project names."""
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_PROJECTS
        and all(_text(project, PROJECT_RE) for project in value)
        and len(set(value)) == len(value)
    )


def valid_cloudflare_pages(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/cloudflare_pages.json` (ADR-524 section 2): the token, the account, the
    project list and the release."""
    return (
        PAGES_FIELDS <= set(body) <= PAGES_FIELDS | {"use"}
        and _text(body["api_token"], PRINTABLE_RE)
        and _text(body["account_id"], ACCOUNT_RE)
        and valid_projects(body["projects"])
        and ("use" not in body or valid_release(body["use"]))
    )


def _subscription(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/claude_subscription.json`, the primary record's like a further one's: a full
    login, the owner's words for it and its own mailbox are as valid there as in the second program's record, so none
    of them keeps `credentials list` or the rotation of `CK` from opening it."""
    from agent_platform.subscriptions import contract_body  # noqa: PLC0415 - subscriptions imports this module

    return contract_body(body)


def valid_rules(value: object) -> bool:
    """The `text` of a `personal_rules` body (ADR-344): 1 to `RULES_MAX_CHARS` characters, not only white space, no
    NUL."""
    return isinstance(value, str) and 1 <= len(value) <= RULES_MAX_CHARS and value.strip() != "" and "\x00" not in value


def _api_key(body: dict[str, Any]) -> bool:
    return set(body) == {"key"} and _text(body["key"], PRINTABLE_RE)


def _personal_rules(body: dict[str, Any]) -> bool:
    return set(body) == {"text"} and valid_rules(body["text"])


def _words(value: object, limit: int) -> bool:
    """1 to `limit` characters, at least one that is not a space, tab or line break, no NUL."""
    return isinstance(value, str) and len(value) <= limit and value.strip("\t\n\r ") != "" and "\x00" not in value


def _words_body(limit: int) -> Callable[[dict[str, Any]], bool]:
    return lambda body: set(body) == {"text"} and _words(body["text"], limit)


def _day(value: object) -> bool:
    """A day the calendar has, as YYYY-MM-DD."""
    if not isinstance(value, str) or DAY_RE.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _entries(body: dict[str, Any], field: str, limit: int) -> list[Any] | None:
    """The list of a body with the one field `field`, None when it is no such list of at most `limit` entries."""
    found = body.get(field) if set(body) == {field} else None
    return found if isinstance(found, list) and len(found) <= limit else None


def _repositories(body: dict[str, Any]) -> bool:
    found = _entries(body, "repositories", MAX_REPOSITORIES)
    return (
        found is not None
        and all(_text(item, REPOSITORY_RE) for item in found)
        and len({item.lower() for item in found}) == len(found)
    )


def _instructions(body: dict[str, Any]) -> bool:
    found = _entries(body, "instructions", MAX_INSTRUCTIONS)
    return found is not None and all(
        isinstance(item, dict)
        and set(item) == {"text", "date"}
        and _words(item["text"], INSTRUCTION_MAX_CHARS)
        and _day(item["date"])
        for item in found
    )


PROGRAM_SUBSCRIPTION_FIELDS = frozenset(
    {"token", "refresh_token", "account_id", "expires_at", "kind", "relogin", "name", "note", "email"}
    | {"use", "mailbox"}
)
PROGRAM_RELOGIN = ("renewal_refused", "logged_out")
MAX_ORGS = 50
"""The most organizations the `use` of a subscription names (ADR-090 section 3)."""
ORG_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LONG_TOKEN_RE = re.compile(r"[!-~]{1,16384}")
ACCOUNT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def valid_use(value: object) -> bool:
    """The sealed `use` of a subscription of either program (ADR-090 section 3): `pool` and at most `MAX_ORGS`
    organizations, each at most once."""
    if not isinstance(value, dict) or set(value) != {"pool", "orgs"} or not isinstance(value["pool"], bool):
        return False
    orgs = value["orgs"]
    return (
        isinstance(orgs, list)
        and len(orgs) <= MAX_ORGS
        and all(isinstance(org, str) and ORG_ID_RE.fullmatch(org) for org in orgs)
        and len(set(orgs)) == len(orgs)
    )


def valid_program_subscription(body: dict[str, Any]) -> bool:
    """A body of `contracts/credentials/openai_subscription.json`: the second agent program's login - a pasted token
    with its expiry when the login names one, or the program's device-code login (`kind` `oauth_login` with the
    refresh token and the account), and `relogin` once a renewal was refused or an admin logged it out (no token then);
    `name`, `note` and `email` are its owner's own words for it (ADR-1882, amendment of 2026-12-24), `use` which
    sessions besides the owner's own may use it (amendment of 2026-12-27), `mailbox` its own mailbox (as in
    `claude_subscription`, ADR-100 section 1)."""

    def fits(name: str, check: Callable[[object], bool]) -> bool:
        return name not in body or check(body[name])

    def words(value: object, most: int) -> bool:
        return isinstance(value, str) and 1 <= len(value) <= most and all(char >= " " for char in value)

    return (
        set(body) <= PROGRAM_SUBSCRIPTION_FIELDS
        and ("token" in body or "relogin" in body)
        and fits("token", lambda value: _text(value, LONG_TOKEN_RE))
        and fits("refresh_token", lambda value: _text(value, LONG_TOKEN_RE))
        and fits("account_id", lambda value: _text(value, ACCOUNT_ID_RE))
        and fits("expires_at", _time)
        and fits("kind", lambda value: value == "oauth_login")
        and fits("relogin", lambda value: isinstance(value, str) and value in PROGRAM_RELOGIN)
        and fits("name", lambda value: words(value, 64))
        and fits("note", lambda value: words(value, 500))
        and fits("email", is_email)
        and fits("use", valid_use)
        and fits("mailbox", lambda box: isinstance(box, dict) and set(box) == MAILBOX_KEYS and valid_mailbox(box))
    )


BODY_CHECKS: dict[str, Callable[[dict[str, Any]], bool]] = {
    "anthropic_api_key": _api_key,
    "openai_api_key": _api_key,
    "openai_subscription": valid_program_subscription,
    "github": valid_github,
    "mailbox": valid_mailbox,
    "dfx_debug": valid_dfx_debug,
    "personal_rules": _personal_rules,
    "kas": valid_kas,
    "cloudflare_pages": valid_cloudflare_pages,
    BOT_KIND: valid_telegram_bot,
    "orchestrator_mission": _words_body(MISSION_MAX_CHARS),
    "orchestrator_repositories": _repositories,
    "orchestrator_instructions": _instructions,
    "orchestrator_state": _words_body(STATE_MAX_CHARS),
}
"""The body check of each kind; every other kind is a subscription record."""


def valid_body(kind: str, body: object) -> bool:
    """Whether `body` is exactly what `contracts/credentials/<kind>.json` allows for a record of `kind`."""
    if not isinstance(body, dict):
        return False
    return BODY_CHECKS.get(kind, _subscription)(body)


# --- records ---


def author_key(account: Account, author: object) -> bytes | None:
    """The signing key of a record's author by the reader's rule of ADR-082 section 9.5, as the web client's
    `authorKey` (`credentials list`, `creds.open_record`): the user, the actor, any other active agent of the user that
    no verified log revokes (ADR-432) or a device the verified logs entitle to the user's `CK`
    (`devicereq.device_keys`); None for anybody else. A record of a replaced agent is re-signed by the rotation of `CK`
    (`credkey`). `read_record` has its narrower rule (`_reader_key`)."""
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    sibling = account.sibling_key(author)
    if sibling is not None:
        return sibling
    return _device_key(account, author)


def _device_key(account: Account, author: object) -> bytes | None:
    from agent_platform.devicereq import device_keys  # noqa: PLC0415 - devicereq imports this module

    found = device_keys(account, author) if isinstance(author, str) else None
    return None if found is None else found[1]


def _reader_key(account: Account, author: object, kind: str) -> bytes | None:
    """The author rule of `read_record` (ADR-082 section 9.14): the user, this agent (the actor) or any other active
    agent of the user (ADR-432) - and for the kind `telegram_bot` only, also a device entitled to the user's `CK`,
    which writes that record's next version when it links a Telegram account (ADR-706 section 3, the addendum of
    ADR-082 section 9.14); None for anybody else."""
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    sibling = account.sibling_key(author)
    if sibling is not None or kind != BOT_KIND:
        return sibling
    return _device_key(account, author)


def _names_kind(record: Mapping[str, Any], kind: str) -> bool:
    """Whether the header of the record the hub answered names `kind`."""
    header = record.get("header")
    return isinstance(header, dict) and header.get("kind") == kind


def closed_code(account: Account, kind: str, record: Mapping[str, Any], body: object) -> str:
    """Why `read_record` gave no usable body of `kind`: `header_invalid` (the hub answered with a record of another
    kind), `author_not_writer` (an author other than the user or this agent wrote it), `record_unreadable` (it does not
    open), or `params_invalid` (its body is not one of the contract)."""
    if not _names_kind(record, kind):
        return "header_invalid"
    if body is not None:
        return "params_invalid"
    author = record["header"].get("author")
    return "record_unreadable" if author in (account.user_id, account.actor) else "author_not_writer"


def read_record(
    account: Account, kind: str, *, devices: bool = False
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """`(stored record, its body)`: the body only when the user, this agent (the actor) or another active agent of the
    user authored it - for `telegram_bot` also a device entitled to the user's `CK`, the device that linked a Telegram
    account (`_reader_key`, ADR-706 section 3), and with `devices` for every kind (`author_key`, the rule of
    `credentials list`), for a caller that only shows or judges the record: a login of a subscription is stored by the
    device that ran it - and a verified `CK` opens it - ADR-082 section 9.5; a record a former
    agent wrote is
    opened again once the rotation of `CK` re-signed it (section 9.14), so nothing it wrote is kept or shown before.
    The signed header must name the user and `kind`: several kinds have the same body, so a hub could else answer with
    the user's own record of another kind."""
    try:
        answer = account.call("GET", f"/v1/me/credentials/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None, None
        raise
    record = answer.get("record")
    if not isinstance(record, dict):
        raise unverified("response_invalid")

    def key_of(writer: object) -> bytes | None:
        return author_key(account, writer) if devices else _reader_key(account, writer, kind)

    return record, _opened(account, kind, record, key_of)


def _opened(
    account: Account, kind: str, record: dict[str, Any], key_of: Callable[[object], bytes | None]
) -> dict[str, Any] | None:
    """The body of the user's record of `kind` when `key_of` names its author's key and a verified `CK` opens it."""
    found = record.get("header")
    writer = found.get("author") if isinstance(found, dict) else None
    try:
        author = key_of(writer)
        if author is None:
            return None
        header = verify_credential(record, author)
        if (header["owner"], header["kind"]) != (account.user_id, kind):
            return None
        key = account.cred_keys()[int(str(header["epoch"]))]
        body = parse_json(open_credential(key, record, author))
    except (CryptoError, KeyError, ValueError):
        return None
    return body if isinstance(body, dict) else None


KEPT = ("name", "note", "use", "mailbox")
"""What a new login of a subscription keeps of the record it replaces, of either kind: its owner's words and its own
mailbox, as on a device (`agent_runner.credentials.subscriptions.KEPT`) and in the web client."""


def _replaced(account: Account, kind: str, record: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """The body of the stored subscription a new login replaces, which keeps its `KEPT`; `current` when `read_record`
    opened it. A login made on a device is the device's record, so it is opened by the rule of `credentials list`
    (`author_key`). A record that does not open is replaced, as a device does it (an empty body), unless only a log that
    cannot be read keeps its author unknown: that failure is raised and nothing is stored, so neither the words nor the
    mailbox are lost."""
    if current is not None:
        return current
    header = record.get("header")
    author = author_key(account, header.get("author") if isinstance(header, dict) else None)
    if author is None:
        for org in account.me().get("orgs", []):
            account.org_log(str(org["org_id"]))
    return _opened(account, kind, record, lambda _writer: author) or {}


def serves_own(kind: str, owner: str, body: Mapping[str, Any]) -> bool:
    """Whether the opened subscription `body` of `kind` serves the own sessions of its `owner`, by the rule of every
    runner (`agent_runner.model.operator.serves_owner`)."""
    from agent_runner.model.provision import unchosen  # noqa: PLC0415 - only a subscription asks for it

    if "use" not in body:
        return not unchosen(kind, body)
    return valid_use(body["use"]) and owner in body["use"]["orgs"]


def said_use(kind: str, owner: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """`body` as a login stored by hand seals it (ADR-1882, "Built: a token entered by hand seals whom it serves"). One
    with a name or a note and no use that serves its owner says so with the owner's use, because only there a missing
    use means something else for each provider (`serves_own`). One that serves nobody without a use stays without: a
    sealed nobody is a choice of its owner, which a move to an organization keeps, where one without a use serves that
    organization. One without a name, a note and a use serves its owner for every provider and stays without: a runner
    from before `own_words` takes a record with a use for a further one, and the own sessions would lose the login
    there."""
    if "use" in body or not {"name", "note"} & set(body) or not serves_own(kind, owner, body):
        return dict(body)
    return {**body, "use": {"pool": False, "orgs": [owner]}}


OWN_SESSIONS = "own_sessions"
"""The use an answer names for a record that serves the own sessions (`subscriptions.OWN_SESSIONS`)."""
CHOOSE_USE = (
    "the login is stored, but this subscription is not released for your user's own sessions, so they do not run on "
    'it: your user opens "My subscriptions" in the web and chooses its use again, with their own sessions'
)
"""What `own_sessions: false` of a login without an ID asks for; no command of this tool names the own sessions."""
OWN_LOGIN = (
    "this subscription is not released for your user's own sessions, so they do not run on it: a login of their own "
    "serves them, with `agent-platform claude login --email <address>` or `agent-platform program login`, whichever is "
    "of its provider; this command releases the subscription to an organization: "
)
"""What `own_sessions: false` of a further record asks for, before the command of its use: no page and no command gives
the own sessions a further record whose use leaves them out."""
FULL_LOGIN = "oauth_login"
"""The kind of a login that renews itself, while it holds its refresh token."""


def whom(record_id: str, use: object) -> dict[str, Any]:
    """What an answer says of the record that holds a login: its ID, whom it serves and the command that changes
    that. A use as `subscriptions.shown_use` shows it that leaves the own sessions out is followed by that fact, and
    its next step names what gives them a login first (`OWN_LOGIN`)."""
    step = f"agent-platform subscriptions use --id {record_id} --org <org_id>"
    if isinstance(use, dict) and use.get("own") is not True:
        return {"subscription_id": record_id, "use": use, "own_sessions": False, "next": OWN_LOGIN + step}
    return {"subscription_id": record_id, "use": use, "next": step}


def lost_renewal(replaced: Mapping[str, Any]) -> dict[str, str]:
    """What an answer adds when the token it stored replaced `replaced`: the kind of a login that renewed itself, which
    this record does not do any more (no token this tool stores does); nothing for any other one, also one that had lost
    its refresh token before."""
    renewed = replaced.get("kind") == FULL_LOGIN and replaced.get("refresh_token")
    return {"replaced": FULL_LOGIN} if renewed else {}


@dataclass
class Told:
    """What the answer to a login of the user's primary subscription says of the record that holds it, for every
    provider alike. `put_record` fills it from the bodies it has in hand, so nothing is read again after the write: the
    one an attempt read, then the one it sealed once the hub stored that, with what it replaced (`lost_renewal`); a
    later attempt replaces both. It keeps no body."""

    id: str = ""
    email: str | None = None
    own: bool = True
    lost: dict[str, str] = field(default_factory=dict)

    def hold(
        self,
        account: Account,
        kind: str,
        record_id: str,
        body: Mapping[str, Any],
        replaced: Mapping[str, Any] | None = None,
    ) -> None:
        """`replaced`: the body a stored write replaced; None while nothing is written, or without one."""
        self.id, self.email = record_id, subaddresses.body_address(kind, dict(body))
        self.own, self.lost = serves_own(kind, account.user_id, body), lost_renewal(replaced or {})

    def answer(self) -> dict[str, Any]:
        """The record, its address, that it held a login that renewed itself, and whom it serves; when its use, or a
        name without one, leaves the own sessions out, that and what the user does then."""
        named = {"subscription_id": self.id, "email": self.email, **self.lost}
        if self.own:
            return {**named, **whom(self.id, OWN_SESSIONS)}
        return {**named, "own_sessions": False, "next": CHOOSE_USE}

    def add_incomplete(self, error: PlatformError) -> None:
        """The same in the `addresses_incomplete` of a login that is stored; its `next` stays the command that stores
        the addresses still due."""
        subaddresses.add_stored(error, **{name: value for name, value in self.answer().items() if name != "next"})


def _hold_stored(
    told: Told, account: Account, kind: str, record: dict[str, Any], current: dict[str, Any] | None
) -> None:
    """The stored record in `told`, for an attempt that writes nothing; one that does not open here counts as one
    without a use, because the answer is about the login whatever this says."""
    try:
        body = _replaced(account, kind, record, current)
    except PlatformError:
        body = {}
    told.hold(account, kind, str(record["header"]["id"]), body)


def _replaced_ts(account: Account, kind: str, record: dict[str, Any] | None) -> object:
    """The `ts` the stored subscription a new login replaces was signed with (`sublist.signed_at`), also of one that
    does not open here; None without one, for another kind and when its signature does not verify: the hub alone could
    have named that time."""
    if record is None or kind not in subaddresses.KINDS:
        return None
    author = author_key(account, record["header"].get("author"))
    try:
        return None if author is None else verify_credential(record, author)["ts"]
    except CryptoError:
        return None


@dataclass
class ReadFirst:
    """The record a write read first, over all its attempts: a later attempt that finds another record in its place is
    refused (`version_conflict`) and writes nothing, since this write was never meant for that one. Of a subscription
    the ID alone does not tell that, because a record deleted and created again may have it, and its signature with it:
    a later attempt goes on only over the state read first or a later version of it (`subscriptions.continues`), else
    it is refused with `subscriptions.REPLACED`. One that did not open has no later version. An attempt that finds none
    creates a record."""

    read: bool = False
    id: object = None
    opened: Any = None
    """The `subscriptions.ReadRecord` of a subscription that was read, None of anything else."""

    def pin(self, record: Mapping[str, Any] | None) -> bool:
        """Keep the record the first attempt read; whether this attempt may write over `record`."""
        header = None if record is None else record.get("header")
        found = header.get("id") if isinstance(header, dict) else None
        if not self.read:
            self.read, self.id = True, found
        return record is None or found == self.id

    def hold(self, record: Mapping[str, Any] | None, opened: Any = None) -> None:
        from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

        if not self.pin(record):
            raise PlatformError("hub_refused", hub_error="version_conflict")
        if self.opened is None:
            self.opened = opened
        elif opened is not None and not subscriptions.continues(self.opened, opened):
            raise PlatformError("hub_refused", hub_error="version_conflict", reason=subscriptions.REPLACED)


def _read_state(kind: str, record: dict[str, Any], body: dict[str, Any]) -> Any:
    """The `subscriptions.ReadRecord` of the stored subscription `record` with the opened `body` (`ReadFirst`)."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

    return subscriptions.read_record(kind, (int(record["header"]["version"]), str(record.get("sig"))), body)


def _put(
    account: Account,
    kind: str,
    body: dict[str, Any],
    guard: Guard | None,
    plain: Fields | None,
    *,
    new_id: str | None,
    first: ReadFirst | None,
    told: Told | None,
) -> dict[str, Any]:
    record, current = read_record(account, kind)
    if record is not None and not _names_kind(record, kind):
        raise unverified("header_invalid")
    found = record.get("header") if record is not None else None
    if current is None and isinstance(found, dict) and found.get("author") in account.former_agents():
        # a former agent of the user (replaced or disconnected) wrote the current version: the rotation re-signs it
        # (section 9.5), so it is never written over and no field the guard keeps is lost
        raise unverified("author_not_writer")
    if first is not None:
        first.pin(record)  # before the guard, which may end this attempt for the caller's next one
    skipped = None if guard is None else guard(body, record, current)
    if skipped is not None:
        if told is not None and record is not None:
            _hold_stored(told, account, kind, record, current)
        return skipped  # nothing is written, so it is no conflict whichever record is there
    replaced = _replaced(account, kind, record, current) if record is not None and kind in subaddresses.KINDS else None
    if first is not None:
        first.hold(record, None if record is None or replaced is None else _read_state(kind, record, replaced))
    if told is not None and record is not None and replaced is not None:
        told.hold(account, kind, str(record["header"]["id"]), replaced)  # `plain` may end the write
    extra = {} if plain is None else dict(plain())
    header = record.get("header") if record is not None else None
    version = int(header["version"]) if isinstance(header, dict) else 0
    record_id = str(header["id"]) if isinstance(header, dict) else new_id or uuid7()
    epoch, key = account.cred_key()
    fields = new_header(
        id=record_id,
        owner=account.user_id,
        kind=kind,
        version=version + 1,
        epoch=epoch,
        author=account.actor,
        ts=sublist.signed_at(kind, _replaced_ts(account, kind, record)),
    )
    further: list[str] = []
    email: str | None = None
    if kind in subaddresses.KINDS:
        # no subscription is stored without its address (ADR-1892 section 6e): refused here before anything is sent
        named, further = subaddresses.SealedFor(record_id, account.user_id, epoch, key), subaddresses.own_orgs(account)
        email = subaddresses.body_address(kind, body)
        extra.update(subaddresses.address_fields(account, named, email, further=further))
        if record is not None and replaced is not None:
            body = {**{name: replaced[name] for name in KEPT if name in replaced}, **body}
            if isinstance(record.get("sig"), str):
                extra["expected_sig"] = record["sig"]  # only over the record the kept fields come from
        body = said_use(kind, account.user_id, body)
    sealed = seal_credential(key, fields, body_json(body), account.signer.sig)
    put = {"record": sealed, "expected_version": version, **extra}
    try:
        answer = sublist.put_over(account, f"/v1/me/credentials/{kind}", put)
    except PlatformError as error:
        subaddresses.explain_required(error)
        raise
    if told is not None:
        # before the addresses still due, whose failure is no other login
        told.hold(account, kind, record_id, body, replaced)
    result, opened = {"stored": True, "version": answer.get("version")}, (version + 1, str(sealed["sig"]))
    # a subscription's: the organizations this write did not name
    return subaddresses.store_beyond(account, record_id, opened, email, orgs=further, named=extra, result=result)


def _another_record(error: PlatformError) -> bool:
    """Whether the hub refused a write because another record is stored: the one the write was based on was deleted and
    the document created again, which counts from 1 again."""
    pointers = error.detail.get("pointers")
    return error.fields.get("hub_error") == "request_invalid" and pointers == ["/record/header/id"]


def put_record(
    account: Account,
    kind: str,
    body: dict[str, Any],
    guard: Guard | None = None,
    plain: Fields | None = None,
    *,
    new_id: str | None = None,
    judges_record: bool = False,
    first: ReadFirst | None = None,
    told: Told | None = None,
) -> dict[str, Any]:
    """Store a new version of the user's record of `kind` (with the further plaintext fields of `plain`, asked for
    only when it is written; `new_id` the ID of the record when none is stored); one retry on a `409
    version_conflict`, for which `guard` judges the record stored then. The retry writes only over the record that was
    read first, of a subscription over that state or a later version of it (`ReadFirst`; `first` when the caller's own
    attempts share it): another one that took its place, also one the hub names (`_another_record`), refuses the write.
    Except with `judges_record`: the caller's `guard` holds the ID of the stored record against its base or builds
    `body` from that record's content (`agent_platform.mission`). A stored subscription whose address did not reach
    every organization is `addresses_incomplete` with the fields of the result (`subaddresses.store_beyond`). `told`
    gets what the caller's answer says of the subscription, from the body this write sealed (`Told`)."""
    held = None if judges_record else first or ReadFirst()
    try:
        return _put(account, kind, body, guard, plain, new_id=new_id, first=held, told=told)
    except PlatformError as error:
        conflict = error.fields.get("hub_error") == "version_conflict"
        if not conflict and not (judges_record and _another_record(error)):
            raise
    return _put(account, kind, body, guard, plain, new_id=new_id, first=held, told=told)
