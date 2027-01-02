"""The form of a `claude.login` and a `program.login` response body, checked in code before the device seals it
(`requests.service.respond`).

`contracts/requests/claude.login.response.json` is the rule; this module states the same in code so the daemon reads
no file of the tree at run time (a change of the contract alone would never reach a running daemon; the release model
counts no `contracts/` file as the runner's): `authorize {url, automation?: "failed", reason?}`, `progress {stage}`,
`verify {frame}` - no picture, the hub stores none (ADR-100 amendment of 2026-12-12) -, `needs_human {vnc_available}`,
`done {email?}`, `failed {code}`; no other field. `program.login` (`contracts/requests/program.login.response.json`)
answers the same, its `authorize` with `user_code` and one reason more (`PROGRAM_REASONS`).
`tests/platform/runner/requests/test_shape.py` holds both to every fixture of their contracts.
The same checks of the agent tool are `agent_platform.devicereq._login`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

URL_RE = re.compile(r"https://[!-~]{1,2040}|http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?(/[!-~]{0,2000})?")
"""`url` of `authorize`: https, or http on the loopback host (hermetic doubles)."""
URL_CHARS = 2048
HTTPS_RE = re.compile(r"https://[!-~]{1,2040}")
"""`url` of a `program.login`: the provider's address, never plain http."""
EMAIL_RE = re.compile(r"[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}")
EMAIL_CHARS = 254
FRAMES = 100
"""The highest `frame` of a `verify`."""
REASONS = frozenset(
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
"""`reason` of `authorize`: why the automation gave up."""
PROGRAM_REASONS = REASONS | {"device_code_off"}
"""The same of `program.login`: the account does not allow the one-time code of its login."""
USER_CODE_RE = re.compile(r"[A-Za-z0-9-]{4,32}")
STAGES = frozenset(
    {
        "waiting",
        "browser_started",
        "email_entered",
        "magic_link_received",
        "authorized",
        "mail_code_received",
        "registered",
        "verified",
    }
)
"""`stage` of `progress`."""
CODES = frozenset(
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
"""`code` of `failed` (`contracts/requests/objects.json#/$defs/failure_code`)."""


def _fields(body: Mapping[str, object], required: set[str], optional: frozenset[str] = frozenset()) -> bool:
    return required <= set(body) <= required | optional


def _text(value: object, pattern: re.Pattern[str], most: int) -> bool:
    return isinstance(value, str) and len(value) <= most and pattern.fullmatch(value) is not None


def _one_of(value: object, names: frozenset[str]) -> bool:
    return isinstance(value, str) and value in names


def login_response(body: Mapping[str, object]) -> bool:
    """Whether `body` follows `contracts/requests/claude.login.response.json` (module docstring)."""
    step = body.get("step")
    if step == "authorize":
        return (
            _fields(body, {"step", "url"}, frozenset({"automation", "reason"}))
            and _text(body["url"], URL_RE, URL_CHARS)
            and body.get("automation", "failed") == "failed"
            and _one_of(body.get("reason", "human_check"), REASONS)
        )
    if step == "progress":
        return _fields(body, {"step", "stage"}) and _one_of(body["stage"], STAGES)
    if step == "verify":
        frame = body.get("frame")
        return (
            _fields(body, {"step", "frame"})
            and isinstance(frame, int)
            and not isinstance(frame, bool)
            and 1 <= frame <= FRAMES
        )
    if step == "needs_human":
        return _fields(body, {"step", "vnc_available"}) and isinstance(body["vnc_available"], bool)
    if step == "done":
        return _fields(body, {"step"}, frozenset({"email"})) and (
            "email" not in body or _text(body["email"], EMAIL_RE, EMAIL_CHARS)
        )
    return step == "failed" and _fields(body, {"step", "code"}) and _one_of(body["code"], CODES)


def program_response(body: Mapping[str, object]) -> bool:
    """Whether `body` follows `contracts/requests/program.login.response.json` (module docstring)."""
    if body.get("step") != "authorize":
        return login_response(body)
    return (
        _fields(body, {"step", "url"}, frozenset({"user_code", "automation", "reason"}))
        and _text(body["url"], HTTPS_RE, URL_CHARS)
        and ("user_code" not in body or _text(body["user_code"], USER_CODE_RE, 32))
        and body.get("automation", "failed") == "failed"
        and _one_of(body.get("reason", "human_check"), PROGRAM_REASONS)
    )
