"""Device requests: the user asks one execution device to act (11-agent-access.md section 8.4, 03-api.md section 4.10,
04-crypto.md section 4.5; twin of `web/src/core/requests/client.ts`, `requests/bodies.ts`, `github/connection.ts`
and `credentials/login.ts`). The hub relays opaque envelopes only; everything is checked here.

- The device's keys come from the verified membership logs (an active device that may read the user's `CK`,
  decertified platform devices excluded), never from the hub; anything else is `device_not_assigned`.
- Which device a request goes to without `--device` the hub decides (`GET /v1/me/devices?purpose=...`, its
  `preferred` device; 03-api.md section 4.1, E-58), the same choice the web shows: `request` for any request
  (`choose_device`, preferring the default workgroup), `github_sign_in`/`github_oauth_app` for a connection,
  `subscription_*` for a subscription's login. The tool keeps only its own
  check of the device's keys against the verified logs: a preferred device they do not confirm is not used
  (`no_device`).
- Without a device (a fresh private org) the tool assigns one to the default workgroup first, as the web does: a
  missing connection is started, not explained.
- A request is sealed with HPKE to the device and signed by the actor (`POST /v1/device-requests`): the agent with
  its own key under its own ID (`header.user`; the device acts for the agent's user, ADR-082), or the user's
  identity. A `github.connect` for a company account also names its organization in plaintext (`org_id`, the hub's
  admin check, ADR-078 section 1).
- Every response of `GET /v1/device-requests/{id}` must be signed by the request's device, name this request, the
  actor, device, kind and its `seq`, open with the actor's key and hold a body the contracts allow for the kind;
  anything else is `unverifiable` and never shown as content. The picture of a check for humans of a `claude.login`
  is no response (the hub stores no pictures, ADR-100 amendment of 2026-12-12): the view's `picture`, relayed by the
  hub, is checked the same way (`seq` = its `frame`) and kept only when it verifies (`picture`).
- The tool waits (polling) up to `--wait` seconds for the next step a person would act on, then returns; a later call
  with `--request` continues. A device code or authorization link is opened in the user's browser.
- No device reads the state of a pull request: the hub keeps it (ADR-1137, ADR-1316; `agent_platform.pullstate`).
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlencode

from agent_guest import profiler
from agent_platform.account import Account, unverified
from agent_platform.credentials import EMAIL_RE, LOGIN_RE, SOURCES, valid_github, valid_scopes
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import may_have_taken_effect, segment
from agent_platform.orgs import device_assign, now_text
from agent_platform.pairing import open_browser
from agent_platform.reader import excluded
from agent_runner.crypto.encoding import b64u_decode, body_json, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import DEVICE
from agent_runner.crypto.log.wraps import cred_readers
from agent_runner.crypto.request import ENC_ALG, open_response, seal_request, verify_response
from agent_runner.telegram.forms import LINK_KIND

KINDS = ("github.connect", "claude.login", "credential.check", "mailbox.check", "vnc.open", "mac.restore")
ENDED = frozenset({"answered", "failed", "expired"})
FAILURE_CODES = frozenset(
    {
        "timeout",
        "busy",
        "credential_missing",
        "code_invalid",
        "login_cli_failed",
        "token_invalid",
        "upstream_error",
        "upstream_unreachable",
        "device_shutdown",
        "token_refused",
        "scope_missing",
        "sso_required",
        "flow_unavailable",
        "github_not_connected",
        "forbidden",
        "no_screen",
        "no_terminal",
        "screen_gone",
        "screen_unreachable",
        "screen_not_started",
        "no_session",
    }
)
NOT_STORED, NOT_USABLE = "login_not_stored", "login_not_usable"
"""The reasons of a login that ended with `token_invalid`: of the automatic one of a stored subscription (`stored` of
the prepared request), whose own account alone is taken, and of any other login, also one followed by its request
alone."""
REQUEST_FAILED = "request_failed"
REQUEST = "request"
"""The purpose of `GET /v1/me/devices` for any device request (03-api.md section 4.1)."""
GITHUB_SIGN_IN = "github_sign_in"
GITHUB_OAUTH_APP = "github_oauth_app"
SUBSCRIPTION_PARALLEL = "subscription_parallel"
"""The purpose of `GET /v1/me/devices` for a Claude login with its options (automatic, a mailbox, a registration): a
device that announced `subscriptions` and `subscriptions.parallel` and not `LOGIN_CLI_MISSING`
(`agent_hub.requests.purposes`)."""
PROGRAM_LOGIN_PURPOSE = "program_login"
"""The purpose of `GET /v1/me/devices` for the second agent program's login (`program.login`): a device that announced
`login.program` - its runner handles the kind and the program's login command is there
(`agent_hub.requests.purposes`)."""
PROGRAM_PARALLEL, PROGRAM_SCREEN = "program_parallel", "program_screen"
"""That login with the options of the first program's one (automatic, a mailbox, a registration; the device announced
`login.program_options`), and with the screen of its sandbox as well (`vnc`)."""
PROGRAM_PURPOSES = frozenset({PROGRAM_LOGIN_PURPOSE, PROGRAM_PARALLEL, PROGRAM_SCREEN})
OWN_WORDS = "subscriptions.own_words"
"""The feature of a runner that keeps the name, note, use and mailbox of the user's primary record of the first program
at a login without an ID, and takes a named one for the login of the own sessions (`agent_runner.sync.ws.FEATURES`)."""
LOGIN_CLI_MISSING = "login.cli_missing"
"""The feature of a device whose login program is missing (`agent_runner.sync.ws.LOGIN_CLI_MISSING`)."""
PROGRAM_LOGIN_FEATURE, PROGRAM_OPTIONS_FEATURE = "login.program", "login.program_options"
"""The features of a device that runs the second program's login, and of every runner that knows it: the latter
without the former says that a login program is missing there (`agent_runner.sync.ws.PROGRAM_LOGIN`)."""
SIGNING_OUTCOMES = ("registered", "scope_missing", "refused")
PROGRESS_STAGES = frozenset(
    {
        "browser_started",
        "email_entered",
        "magic_link_received",
        "authorized",
        "mail_code_received",
        "registered",
        "verified",
    }
)
FALLBACK_REASONS = frozenset(
    {
        "disabled",
        "no_sandbox",
        "human_check",
        "consent_missing",
        "account_missing",
        "unknown_page",
        "mail_timeout",
        "browser_failed",
    }
)
"""Why a login's automation gave up (`authorize.reason`, KOR-73)."""
PROGRAM_FALLBACK_REASONS = FALLBACK_REASONS | {"device_code_off"}
"""The second program's login: `device_code_off` as well - the account does not allow the login with a code."""
IMAGE_DATA_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
IMAGE_DATA_MAX = 136536
MAX_FRAMES = 100
MAX_SIDE = 4096
URL_RE = re.compile(r"https://[!-~]{1,2040}|http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?(/[!-~]{0,2000})?")
USER_CODE_RE = re.compile(r"[A-Z0-9-]{4,16}")
CODE_RE = re.compile(r"[!-~]{1,512}")
MAC_BOX_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
POLL_S = 2.0
WAIT_MAX_S = 600
VNC_KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}")
VNC_PASSWORD_RE = re.compile(r"[A-Za-z0-9]{8}")
VNC_IDLE_MAX = 900
VNC_REASONS = frozenset({"ended", "idle", "closed", "unpaired", "timeout", "broken", "unreachable"})
"""Why a VNC connection ended (`vnc.open` `done.reason`, ADR-106)."""
TERMINAL_KIND = "terminal.attach"
SSH_KEY_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}")
TERMINAL_REASONS = frozenset({"closed", "refused", "unpaired", "timeout", "broken", "unreachable"})
"""Why the person's terminal on a session's pane ended (`terminal.attach` `done.reason`, ADR-544)."""
TERMINAL_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]{1,1023}")
"""A path of a file in the session's sandbox (`terminal.attach` `files.paths`): typed into the pane as it is, so no
space, quote or control character."""
OPERATE_KIND = "browser.operate"
OPERATE_REASONS = frozenset({"closed", "idle", "unpaired", "timeout", "broken", "unreachable"})
"""Why a conversation with a session's browser ended (`browser.operate` `done.reason`, ADR-5285)."""
MAX_TERMINAL_FILES = 10
"""At most this many files per follow-up (`agent_runner.crypto.attachment.MAX_ATTACHMENTS`)."""

Keys = tuple[bytes, bytes]


def _keys(value: dict[str, Any], required: set[str], optional: frozenset[str] = frozenset()) -> bool:
    return required <= set(value) <= required | optional


def _match(value: object, pattern: re.Pattern[str], most: int = 2048) -> bool:
    return isinstance(value, str) and len(value) <= most and pattern.fullmatch(value) is not None


def _github(body: dict[str, Any]) -> bool:
    if body.get("step") == "device_code":
        seconds = body.get("expires_in")
        return (
            _keys(body, {"step", "user_code", "verification_uri", "expires_in"})
            and _match(body.get("user_code"), USER_CODE_RE)
            and _match(body.get("verification_uri"), URL_RE)
            and isinstance(seconds, int)
            and not isinstance(seconds, bool)
            and 1 <= seconds <= 3600
        )
    # with an existing token (KOR-25) `done` names the token's scopes and the source; with GitHub identities (KOR-47)
    # the record, the outcome of `signing_key` and, for a company account, the credential body for the admin's client
    return (
        body.get("step") == "done"
        and _keys(body, {"step", "login"}, frozenset({"scopes", "source", "identity_id", "signing", "body"}))
        and _match(body.get("login"), LOGIN_RE)
        and ("scopes" not in body or valid_scopes(body["scopes"]))
        and body.get("source", SOURCES[0]) in SOURCES
        and ("identity_id" not in body or is_uuid7(body["identity_id"]))
        and body.get("signing", SIGNING_OUTCOMES[0]) in SIGNING_OUTCOMES
        and ("body" not in body or (isinstance(body["body"], dict) and valid_github(body["body"])))
    )


def _count(value: object, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= most


def _image(value: object) -> bool:
    """The picture of a check for humans (`claude.login.picture` `image`, KOR-73): JPEG in base64 with its size."""
    return (
        isinstance(value, dict)
        and _keys(value, {"width", "height", "data"})
        and _count(value["width"], MAX_SIDE)
        and _count(value["height"], MAX_SIDE)
        and isinstance(value["data"], str)
        and 4 <= len(value["data"]) <= IMAGE_DATA_MAX
        and IMAGE_DATA_RE.fullmatch(value["data"]) is not None
    )


def _login(body: dict[str, Any]) -> bool:
    step = body.get("step")
    if step == "authorize":
        return (
            _keys(body, {"step", "url"}, frozenset({"automation", "reason"}))
            and _match(body.get("url"), URL_RE)
            and body.get("automation", "failed") == "failed"
            and body.get("reason", "human_check") in FALLBACK_REASONS
        )
    if step == "verify":  # the picture comes apart, through the hub's relay (`picture`)
        return _keys(body, {"step", "frame"}) and _count(body["frame"], MAX_FRAMES)
    if step == "needs_human":
        return _keys(body, {"step", "vnc_available"}) and isinstance(body["vnc_available"], bool)
    if step == "progress":
        return _keys(body, {"step", "stage"}) and body.get("stage") in PROGRESS_STAGES
    email_valid = "email" not in body or _match(body["email"], EMAIL_RE, 254)
    return step == "done" and _keys(body, {"step"}, frozenset({"email"})) and email_valid


PROGRAM_LOGIN = "program.login"
"""The second agent program's subscription login (the owner decision of 2026-12-14), routed like `claude.login`."""
LOGIN_KINDS = ("claude.login", PROGRAM_LOGIN)
"""The subscription logins of both programs: the same steps, pictures and follow-ups."""
PROGRAM_URL_RE = re.compile(r"https://[!-~]{1,2040}")
PROGRAM_CODE_RE = re.compile(r"[A-Za-z0-9-]{4,32}")


def _program_login(body: dict[str, Any]) -> bool:
    """`contracts/requests/program.login.response.json`: `authorize` with the address and, where the program shows
    one, the code to confirm there; every other step as of `claude.login` (`failed` is checked for every kind)."""
    if body.get("step") == "authorize":
        return (
            _keys(body, {"step", "url"}, frozenset({"user_code", "automation", "reason"}))
            and _match(body.get("url"), PROGRAM_URL_RE)
            and ("user_code" not in body or _match(body["user_code"], PROGRAM_CODE_RE, 32))
            and body.get("automation", "failed") == "failed"
            and body.get("reason", "human_check") in PROGRAM_FALLBACK_REASONS
        )
    return _login(body)


def _check(body: dict[str, Any]) -> bool:
    return body.get("step") == "done" and _keys(body, {"step", "valid"}) and isinstance(body.get("valid"), bool)


def _vnc(body: dict[str, Any]) -> bool:
    """A response to `vnc.open` (ADR-106): the connection's key and one-time password, or why it ended."""
    if body.get("step") == "vnc":
        seconds = body.get("idle_seconds")
        return (
            _keys(body, {"step", "key", "password", "idle_seconds"})
            and _match(body.get("key"), VNC_KEY_RE)
            and _match(body.get("password"), VNC_PASSWORD_RE)
            and isinstance(seconds, int)
            and not isinstance(seconds, bool)
            and 1 <= seconds <= VNC_IDLE_MAX
        )
    return body.get("step") == "done" and _keys(body, {"step", "reason"}) and body.get("reason") in VNC_REASONS


def _terminal(body: dict[str, Any]) -> bool:
    """A response to `terminal.attach` (ADR-544): the tunnel key and the VM's SSH host key, the paths of the files of a
    follow-up in the session's sandbox (section "Files into the window"), or why it ended."""
    if body.get("step") == "terminal":
        return (
            _keys(body, {"step", "key", "host_key"})
            and _match(body.get("key"), VNC_KEY_RE)
            and _match(body.get("host_key"), SSH_KEY_RE)
        )
    if body.get("step") == "files":
        paths = body.get("paths")
        return (
            _keys(body, {"step", "paths"})
            and isinstance(paths, list)
            and 1 <= len(paths) <= MAX_TERMINAL_FILES
            and all(_match(path, TERMINAL_PATH_RE, 1024) for path in paths)
        )
    return body.get("step") == "done" and _keys(body, {"step", "reason"}) and body.get("reason") in TERMINAL_REASONS


def _operate(body: dict[str, Any]) -> bool:
    """A response to `browser.operate` (ADR-5285): the key of the conversation's tunnel, or why it ended. The steps and
    their answers go through the tunnel, never through the hub's store."""
    if body.get("step") == "operate":
        return _keys(body, {"step", "key"}) and _match(body.get("key"), VNC_KEY_RE)
    return body.get("step") == "done" and _keys(body, {"step", "reason"}) and body.get("reason") in OPERATE_REASONS


def _mac_restore(body: dict[str, Any]) -> bool:
    """`contracts/requests/mac.restore.response.json` (`done`; `failed` is checked for every kind)."""
    problem = body.get("problem")
    return (
        body.get("step") == "done"
        and _keys(body, {"step", "box", "state", "problem"})
        and _match(body.get("box"), MAC_BOX_RE, 32)
        and body.get("state") in ("erasing", "failed")
        and (problem is None or (isinstance(problem, str) and len(problem) <= 500))
    )


PROFILE_KIND = "process.profile"
PROFILE_TARGETS = ("control", "server", "runner")
PROFILE_CHUNKS = profiler.MAX_CHUNKS
PROFILE_CHUNK_CHARS = 218456
"""Base64 of at most 160 KiB of the profile's gzip (`contracts/requests/process.profile.response.json`)."""
PROFILE_VM_RE = re.compile(r"[a-z][a-z0-9-]{0,62}")
BASE64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _profile(body: dict[str, Any]) -> bool:
    """`contracts/requests/process.profile.response.json`: a `chunk` of the profile, or the final `done`."""
    if body.get("step") == "chunk":
        return (
            _keys(body, {"step", "index", "data"})
            and type(body["index"]) is int
            and 0 <= body["index"] < PROFILE_CHUNKS
            and _match(body["data"], BASE64_RE, PROFILE_CHUNK_CHARS)
            and len(body["data"]) >= 4
        )
    vm, mode = body.get("vm"), body.get("mode")
    return (
        body.get("step") == "done"
        and _keys(body, {"step", "target", "vm", "mode", "format", "bytes", "sha256", "chunks"})
        and body["target"] in PROFILE_TARGETS
        and (vm is None or _match(vm, PROFILE_VM_RE, 63))
        and mode in profiler.FORMATS
        and body["format"] == profiler.FORMATS[str(mode)]
        and type(body["bytes"]) is int
        and 0 <= body["bytes"] <= profiler.MAX_OUTPUT_BYTES
        and _match(body["sha256"], SHA256_RE, 64)
        and _count(body["chunks"], PROFILE_CHUNKS)
    )


def _telegram_link(body: dict[str, Any]) -> bool:
    """`contracts/requests/telegram.link.response.json` (`done`: the device wrote the record's next version with the
    account; it names no Telegram ID; `failed` is checked for every kind)."""
    return body.get("step") == "done" and set(body) == {"step"}


MAILBOX_SIGNIN, TELEGRAM_SIGNIN = "mailbox.signin", "telegram.signin"
"""The sign-ins of an account of the person's own in phases (ADR-4749 section 4): a mailbox at its provider
(`agent_platform.mailboxes`) and the Telegram account of the vault (`agent_platform.vault`)."""
REFRESH_TOKEN_RE = re.compile(r"[!-~]{1,4096}")
FAILURE_REASONS: dict[str, frozenset[str]] = {
    MAILBOX_SIGNIN: frozenset(
        {
            "request",
            "address",
            "callback",
            "denied",
            "state",
            "token_refused",
            "no_refresh_token",
            "unreachable",
            "timeout",
        }
    ),
    TELEGRAM_SIGNIN: frozenset(
        {
            "request",
            "library_missing",
            "code",
            "password",
            "phone",
            "app",
            "flood",
            "refused",
            "unreachable",
            "timeout",
        }
    ),
}
"""The kinds whose `failed` may name a `reason` beside its code, and the reasons: a fixed word of the device
(`contracts/requests/<kind>.response.json`), never a value of the sign-in."""


def _mailbox_signin(body: dict[str, Any]) -> bool:
    """`contracts/requests/mailbox.signin.response.json`: the provider's page of phase one, or the refresh token of
    phase two with the client and the tool's note of the mailbox, which the device hands back (`failed` is checked for
    every kind). The record's own form is checked where it is sealed (`mailboxes`)."""
    if body.get("step") == "authorize":
        return _keys(body, {"step", "url"}) and _match(body.get("url"), PROGRAM_URL_RE)
    return (
        body.get("step") == "done"
        and _keys(body, {"step", "refresh_token", "client", "mailbox"})
        and _match(body["refresh_token"], REFRESH_TOKEN_RE, 4096)
        and isinstance(body["client"], dict)
        and isinstance(body["mailbox"], dict)
    )


def _telegram_signin(body: dict[str, Any]) -> bool:
    """`contracts/requests/telegram.signin.response.json`: the device waits for the code or the two-step password, or
    the signed-in account's fields with the tool's note of the item (`failed` is checked for every kind). The item's
    own form is checked where it is sealed (`vault`)."""
    if body.get("step") in ("code", "password"):
        return _keys(body, {"step"})
    fields = body.get("fields")
    return (
        body.get("step") == "done"
        and _keys(body, {"step", "fields", "item"})
        and isinstance(fields, dict)
        and set(fields) == {"api_id", "api_hash", "session"}
        and all(isinstance(value, str) and 1 <= len(value) <= 1024 for value in fields.values())
        and isinstance(body["item"], dict)
    )


CHECKS: dict[str, Callable[[dict[str, Any]], bool]] = {
    MAILBOX_SIGNIN: _mailbox_signin,
    TELEGRAM_SIGNIN: _telegram_signin,
    "github.connect": _github,
    "claude.login": _login,
    PROGRAM_LOGIN: _program_login,
    "credential.check": _check,
    "mailbox.check": _check,
    "model.check": _check,  # ADR-1027: on the central executor only (`agent_platform.modelcreds`)
    "vnc.open": _vnc,
    "mac.restore": _mac_restore,
    PROFILE_KIND: _profile,
    TERMINAL_KIND: _terminal,
    OPERATE_KIND: _operate,
    LINK_KIND: _telegram_link,
}


def response_body(kind: str, body: object) -> dict[str, Any] | None:
    """The response body of a device for `kind`, or None when the contracts do not allow it."""
    if not isinstance(body, dict):
        return None
    if body.get("step") == "failed":
        reasons = FAILURE_REASONS.get(kind, frozenset())
        named = frozenset({"reason"}) if reasons else frozenset()
        valid = (
            _keys(body, {"step", "code"}, named)
            and body.get("code") in FAILURE_CODES
            and ("reason" not in body or (isinstance(body["reason"], str) and body["reason"] in reasons))
        )
        return body if valid else None
    return body if CHECKS[kind](body) else None


# --- devices ---


def device_keys(account: Account, device: str) -> Keys | None:
    """`(kem, sig)` of a device the user may address, from the verified logs (module docstring)."""
    for item in account.me().get("orgs", []):
        try:
            log = account.org_log(str(item["org_id"]))
            skip = excluded(account, log)
        except (PlatformError, KeyError, TypeError):
            continue
        found = log.state.member(device)
        if found is None or found.kind != DEVICE:
            continue
        if device in cred_readers([log.state], account.user_id, skip):
            return b64u_decode(found.kem, 32), b64u_decode(found.sig, 32)
    return None


def org_device_keys(account: Account, org: str, device: str) -> Keys | None:
    """`(kem, sig)` of a device that reads the organization's credential key in its verified log (ADR-1892: the device
    of a login or check of the organization's subscription)."""
    log = account.org_log(org)
    found = log.state.member(device)
    if found is None or found.kind != DEVICE or device not in cred_readers([log.state], org, excluded(account, log)):
        return None
    return b64u_decode(found.kem, 32), b64u_decode(found.sig, 32)


def org_serving_device(account: Account, org: str, device: str | None, purpose: str) -> tuple[str, Keys, list[str]]:
    """As `serving_device`, among the devices of the organization `org` that read its credential key (ADR-1892);
    `no_device` with `reason` otherwise."""
    rows, preferred = for_purpose(account, purpose, org=org)
    able = {str(row.get("device_id")): row["can"] for row in rows}
    chosen = preferred if device is None else uuid_argument(device)
    serves = chosen is not None and purpose in able.get(chosen, [])
    keys = org_device_keys(account, org, chosen) if serves and chosen is not None else None
    if chosen is None or keys is None:
        raise PlatformError("no_device", reason=serving_reason(rows, purpose, device, chosen, serves=serves))
    return chosen, keys, able[chosen]


def home_wg(account: Account) -> str | None:
    """The default workgroup of the user's private org (else of the first org)."""
    orgs = [item for item in account.me().get("orgs", []) if isinstance(item, dict)]
    orgs.sort(key=lambda item: item.get("private") is not True)
    return str(orgs[0]["default_wg"]) if orgs else None


def for_purpose(
    account: Account, purpose: str, *, org: str | None = None, wg: str | None = None, task: str | None = None
) -> tuple[list[dict[str, Any]], str | None]:
    """`GET /v1/me/devices?purpose=...`: the rows in the hub's order for the purpose and the device the hub prefers
    (03-api.md section 4.1, E-58: the hub chooses, the tool shows); `response_invalid` for a malformed `preferred` or
    a row whose `can` is not a list of texts (the web's `isTexts(value.can)`)."""
    query = {"purpose": purpose, **{name: value for name, value in (("org", org), ("wg", wg), ("task", task)) if value}}
    answer = account.call("GET", f"/v1/me/devices?{urlencode(query)}")
    preferred = answer.get("preferred")
    if preferred is not None and not isinstance(preferred, str):
        raise unverified("response_invalid")
    rows = rows_of(answer, "devices")
    if not all(isinstance(row.get("can"), list) and all(isinstance(name, str) for name in row["can"]) for row in rows):
        raise unverified("response_invalid")
    return rows, preferred


def preferred_device(
    account: Account, purpose: str, *, org: str | None = None, wg: str | None = None, task: str | None = None
) -> tuple[str, Keys] | None:
    """The device the hub prefers for the purpose with its keys from the verified logs; None without one or when the
    verified logs do not confirm it (the tool's own zero-trust check, module docstring)."""
    return confirmed(account, for_purpose(account, purpose, org=org, wg=wg, task=task)[1])


def confirmed(account: Account, chosen: str | None) -> tuple[str, Keys] | None:
    """The device with its keys when the verified logs confirm it (module docstring), None otherwise."""
    keys = None if chosen is None else device_keys(account, chosen)
    return None if chosen is None or keys is None else (chosen, keys)


def choose_device(account: Account, device: str | None, purpose: str = REQUEST) -> tuple[str, Keys]:
    """The named device, else the one the hub prefers for the purpose (preferring the default workgroup); without any
    device one is assigned to the default workgroup first."""
    if device is not None:
        keys = device_keys(account, uuid_argument(device))
        if keys is None:
            raise PlatformError("no_device", reason="device_not_assigned")
        return device, keys
    home = home_wg(account)
    rows, chosen = for_purpose(account, purpose, wg=home)
    if not rows and home is not None:
        print("agent-platform: no device yet; assigning one to the default workgroup", file=sys.stderr)
        device_assign(account, home)
        rows, chosen = for_purpose(account, purpose, wg=home)
    found = confirmed(account, chosen)
    if found is None:
        raise PlatformError("no_device")
    return found


def serving_device(
    account: Account, device: str | None, purpose: str, *, assign: bool = False, feature: str | None = None
) -> tuple[str, Keys, list[str]]:
    """The named device when it can serve `purpose`, else the one the hub prefers for it (the default workgroup
    first, online only), with its keys from the verified logs and the purposes it `can` serve. With `assign` and
    without any device one is assigned to the default workgroup first (as `choose_device`). With `feature` only a device
    that announced it serves the purpose, and without a named one the first such device online in the hub's order is
    taken. Without one: `no_device` with `reason` (`serving_reason`)."""
    home = home_wg(account)
    rows, preferred = for_purpose(account, purpose, wg=home)
    if assign and device is None and not rows and home is not None:
        print("agent-platform: no device yet; assigning one to the default workgroup", file=sys.stderr)
        device_assign(account, home)
        rows, preferred = for_purpose(account, purpose, wg=home)
    if feature is not None:
        rows = [
            row if feature in _features(row) else {**row, "can": [name for name in row["can"] if name != purpose]}
            for row in rows
        ]
        serving = [str(row.get("device_id")) for row in rows if purpose in row["can"] and row.get("online") is True]
        preferred = preferred if preferred in serving else next(iter(serving), None)
    able = {str(row.get("device_id")): row["can"] for row in rows}  # a list of texts (`for_purpose`)
    chosen = preferred if device is None else uuid_argument(device)
    serves = chosen is not None and purpose in able.get(chosen, [])
    found = confirmed(account, chosen) if serves else None
    if found is None:
        raise PlatformError("no_device", reason=serving_reason(rows, purpose, device, chosen, serves=serves))
    return found[0], found[1], able[found[0]]


def serving_reason(
    rows: list[dict[str, Any]], purpose: str, device: str | None, chosen: str | None, *, serves: bool
) -> str:
    """Why no device serves `purpose`: `device_not_assigned` (no device at all, or the verified logs do not confirm
    the chosen one), `device_offline` (a device can serve it but none is online: the web's "no device"),
    `login_cli_missing` (the login program of `purpose` is missing on the named device, or without a name on one of
    the devices, `_lacks_program`; how it gets there: runner-installation.md §1 for Claude Code, §4 `program_login_cli`
    for Codex, which nobody installs by hand) or `device_outdated` (no device can serve it, or the named one cannot: an
    older one announces nothing of its login program)."""
    if serves or not rows:
        return "device_not_assigned"
    if device is None and any(purpose in row["can"] for row in rows):
        return "device_offline"
    named = [row for row in rows if device is None or str(row.get("device_id")) == chosen]
    if any(_lacks_program(_features(row), purpose) for row in named):
        return "login_cli_missing"
    return "device_outdated"


def _lacks_program(features: list[str], purpose: str) -> bool:
    """Whether a device with these features cannot serve `purpose` because a login program is missing there: the first
    program's (`LOGIN_CLI_MISSING`, without which a device offers the login of neither), or the second's, whose login a
    runner that knows it then leaves out of its features. The web decides alike (`missingCause`)."""
    if LOGIN_CLI_MISSING in features:
        return True
    known = purpose in PROGRAM_PURPOSES and PROGRAM_OPTIONS_FEATURE in features
    return known and PROGRAM_LOGIN_FEATURE not in features


def _features(row: dict[str, Any]) -> list[str]:
    found = row.get("features")
    return [name for name in found if isinstance(name, str)] if isinstance(found, list) else []


def without_feature(account: Account, feature: str) -> list[str]:
    """The user's active devices, online or not, that did not announce `feature`, sorted (`GET /v1/me/devices`)."""
    rows = rows_of(account.call("GET", "/v1/me/devices"), "devices")
    return sorted({str(row.get("device_id")) for row in rows if feature not in _features(row)})


# --- requests ---


def submit(
    account: Account,
    target: tuple[str, Keys],
    kind: str,
    body: dict[str, Any],
    follows: str = "",
    *,
    org: str | None = None,
    slot: str | None = None,
) -> dict[str, Any]:
    """Seal and post a request to the device `(id, keys)` (with `org`: the plaintext `org_id` of a company account;
    with `slot`: the plaintext subject of a root, the subscription of a login (`LOGIN_KINDS`), so logins of different
    subscriptions run side by side, ADR-100 section 2); the prepared request `{id, kind, device, keys}`. A failure
    after which the request may exist all the same (`hub.may_have_taken_effect`) names it as `request_id`."""
    device, keys = target
    header = {
        "v": 1,
        "id": uuid7(),
        "user": account.actor,
        "device": device,
        "kind": kind,
        "follows": follows,
        "ts": now_text(),
        "enc_alg": ENC_ALG,
    }
    envelope = seal_request(header, keys[0], body_json(body), account.signer.sig)
    plain: dict[str, Any] = {} if org is None else {"org_id": org}
    if slot is not None:
        plain["slot"] = slot
    try:
        answer = account.call("POST", "/v1/device-requests", {"envelope": envelope, **plain})
    except PlatformError as error:
        if may_have_taken_effect(error):
            error.fields["request_id"] = header["id"]  # the request may exist: the failure names it
        raise
    if answer.get("request_id") != header["id"] or not isinstance(answer.get("state"), str):
        failed = unverified("response_invalid")
        failed.fields["request_id"] = header["id"]  # the hub answered, so the request may exist
        raise failed
    return {"id": header["id"], "kind": kind, "device": device, "keys": keys}


def _open(account: Account, prepared: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("seq")
    seq = raw if isinstance(raw, int) else 0
    sig = prepared["keys"][1]
    try:
        envelope = item["envelope"]
        header = verify_response(envelope, sig)
        expected = {
            "in_reply_to": prepared["id"],
            "user": account.actor,
            "device": prepared["device"],
            "kind": prepared["kind"],
            "seq": seq,
        }
        if seq < 1 or any(header[name] != value for name, value in expected.items()):
            return {"seq": seq, "status": "unverifiable", "code": "header_invalid"}
        body = response_body(prepared["kind"], parse_json(open_response(account.signer.kem, envelope, sig)))
        if body is None:
            return {"seq": seq, "status": "unverifiable", "code": "params_invalid"}
        return {"seq": seq, "status": "verified", "final": header["final"] is True, "body": body}
    except CryptoError as error:
        return {"seq": seq, "status": "unverifiable", "code": error.code}
    except (KeyError, TypeError):
        return {"seq": seq, "status": "unverifiable", "code": "header_invalid"}


def read(account: Account, prepared: dict[str, Any]) -> dict[str, Any]:
    """The request's state and its responses, every one checked and opened (module docstring)."""
    view = account.call("GET", f"/v1/device-requests/{segment(prepared['id'])}")
    if (
        view.get("request_id") != prepared["id"]
        or view.get("kind") != prepared["kind"]
        or view.get("device_id") != prepared["device"]
        or not isinstance(view.get("state"), str)
    ):
        raise unverified("response_invalid")
    responses = [_open(account, prepared, item) for item in rows_of(view, "responses")]
    responses.sort(key=lambda item: int(item["seq"]))
    found = {"state": view["state"], "expires_at": view.get("expires_at"), "responses": responses}
    return {**found, "picture": picture(account, prepared, view.get("picture")), "waits": waits(view.get("waits"))}


def waits(item: object) -> dict[str, Any] | None:
    """Since when an automatic login waits for memory on its device and its place in the queue, as the hub stored them
    (`agent_hub.requests.places`); None when it does not wait (also an older hub)."""
    if not isinstance(item, dict) or not isinstance(item.get("since"), str) or type(item.get("place")) is not int:
        return None
    return {"place": item["place"], "since": item["since"]}


def picture(account: Account, prepared: dict[str, Any], item: object) -> dict[str, Any] | None:
    """The relayed picture of a check for humans (`picture` of the request's view, ADR-100 amendment of 2026-12-12):
    `{frame, image}` when its envelope is signed by the request's device, names this request, the actor, device and
    kind with `seq` = `frame` and not final, opens with the actor's key and holds its `*.login.picture`; None for none
    (also an older hub) and for anything else - a picture is never shown unverified."""
    if prepared["kind"] not in LOGIN_KINDS or not isinstance(item, dict):
        return None
    frame, sig = item.get("frame"), prepared["keys"][1]
    try:
        envelope = item["envelope"]
        header = verify_response(envelope, sig)
        expected = {
            "in_reply_to": prepared["id"],
            "user": account.actor,
            "device": prepared["device"],
            "kind": prepared["kind"],
            "seq": frame,
            "final": False,
        }
        if any(header[name] != value for name, value in expected.items()):
            return None
        body = parse_json(open_response(account.signer.kem, envelope, sig))
    except (CryptoError, KeyError, TypeError):
        return None
    valid = (
        isinstance(body, dict)
        and _keys(body, {"frame", "image"})
        and body["frame"] == frame
        and _count(frame, MAX_FRAMES)
        and _image(body["image"])
    )
    return cast(dict[str, Any], body) if valid else None


ORG_SUBSCRIPTION_KINDS = frozenset({"claude.login", "mailbox.check", "program.login", "vnc.open"})
"""The kinds a request about an organization's subscription may be of (ADR-1892, `agent_hub.requests.store.ORG_KINDS`;
`program.login` the login of the organization's subscription of the second program, ADR-1882 as amended on
2026-12-21): its device holds the organization's key, and its follow-ups and its screen name the organization again."""


def resume(account: Account, request: str, kinds: tuple[str, ...], *, org: str | None = None) -> dict[str, Any]:
    """The prepared request of an earlier call, from the hub's view and the verified logs; `org`: a request about an
    organization's subscription (ADR-1892), whose device holds the organization's key - also without it when the hub's
    view names the organization of such a request (`org_id`), so a follow-up (`subscriptions login --request`,
    `subscriptions check`) and the screen (`vnc --login`) of an admin's login find its device. A given `org` the view
    contradicts is `invalid_argument`. The prepared request names it as `org` (None for a user's own)."""
    view = account.call("GET", f"/v1/device-requests/{segment(uuid_argument(request))}")
    kind, device = view.get("kind"), view.get("device_id")
    if kind not in kinds or not isinstance(device, str):
        raise PlatformError("invalid_argument", reason="request_kind")
    named = view.get("org_id")
    if kind in ORG_SUBSCRIPTION_KINDS and isinstance(named, str):
        if org is not None and org != named:
            raise PlatformError("invalid_argument", reason="org")
        org = uuid_argument(named)
    keys = device_keys(account, device) if org is None else org_device_keys(account, org, device)
    if keys is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    return {"id": request, "kind": kind, "device": device, "keys": keys, "org": org}


def latest(view: dict[str, Any]) -> dict[str, Any] | None:
    verified = [item for item in view["responses"] if item["status"] == "verified"]
    return cast(dict[str, Any], verified[-1]["body"]) if verified else None


def progress(view: dict[str, Any]) -> dict[str, Any]:
    """The flow's state: the newest verified response decides; a hub state that ended the request without a final
    answer is `failed` with `timeout` (expired) or `request_failed`. Without an answer yet it is `waiting`, or `queued`
    with its `place` and `since` while the login waits for memory on its device (`waits`)."""
    body = latest(view)
    if body is not None and body["step"] in ("done", "failed"):
        return body
    if view["state"] == "expired":
        return {"step": "failed", "code": "timeout"}
    if view["state"] == "failed":
        return {"step": "failed", "code": REQUEST_FAILED}
    if body is not None:
        return body
    queued = view.get("waits")
    return {"step": "waiting"} if queued is None else {"step": "queued", **queued}


def check_wait(seconds: int) -> None:
    """`invalid_argument` unless `seconds` is a wait `wait` takes (0 to `WAIT_MAX_S`); a command checks it before it
    sends anything."""
    if not 0 <= seconds <= WAIT_MAX_S:
        raise PlatformError("invalid_argument")


def wait(account: Account, prepared: dict[str, Any], seconds: int, steps: frozenset[str]) -> dict[str, Any]:
    """Read the request until its progress reaches one of `steps` or `seconds` passed; the last progress."""
    check_wait(seconds)
    deadline = time.monotonic() + seconds
    while True:
        found = progress(read(account, prepared))
        if found["step"] in steps or time.monotonic() >= deadline:
            return found
        time.sleep(POLL_S)


def finish(prepared: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """The result of a flow step; a failure is `device_request_failed` with its code. A login that was not stored
    (`token_invalid`) names the way out (`NOT_STORED`, `NOT_USABLE`)."""
    if found["step"] == "failed":
        login = prepared.get("kind") in LOGIN_KINDS and found["code"] == "token_invalid"
        why = {"reason": NOT_STORED if prepared.get("stored") is True else NOT_USABLE} if login else {}
        raise PlatformError("device_request_failed", failure=found["code"], request_id=prepared["id"], **why)
    return {"request_id": prepared["id"], "device_id": prepared["device"], **found}


def show_in_browser(environ: Any, url: str, what: str) -> None:
    print(f"agent-platform: {what}: {url}", file=sys.stderr)
    open_browser(environ, url, f"agent-platform: open {url}")
