"""Model access of the further agent programs through the central model relay only (ADR-1027, ADR-538 section 3).

ADR-1027 admits two agent programs next to the first one: ``codex-app-server`` (provider family ``openai``) and
``antigravity-cli`` (family ``google``). Owner decision E-62/ADR-538 of 2026-12-12: keys and logins of these families
never pass a runner device. The guest gateway therefore has exactly one upstream for them - the central model relay of
ADR-538 section 3 - and it reaches the relay only with a **session grant** the central executor sealed to the guest's
boot key (P3). The runner carries the sealed grant and cannot open it.

This module holds that rule and nothing that could weaken it:

* ``PROGRAMS`` - agent program -> ``Program`` (family, whether it is relay-only); ``program_of(name)`` raises
  ``RelayError("request_invalid")`` for an unknown name, so a session never runs another program than it was started
  with (no fallback, ADR-1027).
* ``parse_relay(body, opener)`` - the provisioning of a relay-only session: ``{relay_url, sealed_grant, access,
  models_allowed}``. Every field of a plaintext provider credential (``PLAINTEXT_FIELDS``: ``upstream_base_url``,
  ``auth_header``, ``auth_value``, ``extra_headers``) is refused (``RelayError("plaintext_refused")``) whatever else the
  body holds: there is no code path that takes a provider key from the runner. Without a grant opener - a guest without
  the boot key of P3, which is every guest of this stand - the provisioning is ``RelayError("combination_unavailable",
  detail "relay")``.
* ``RelayCredential`` - an opened grant: the relay's address and the grant; ``upstream_headers`` removes everything
  the session sent that could carry a credential (``Authorization``, ``x-api-key``, ``x-goog-api-key``, cookies,
  hop-by-hop headers) and adds only ``Authorization: Bearer <grant>``; ``repr`` never shows the grant. ``wire`` is the
  family's wire of the relay's registry (ADR-1027 section 7: ``openai-responses``, ``gemini``); the gateway reaches the
  relay at ``<relay>/<wire><route>``.
* ``GrantOpener`` - the protocol of P3's boot key (``open(sealed, session_id) -> grant``); this module has none and
  creates none (P3 part 1, pull request #1029, brings the boot key). ``install_opener`` is the one place P3 hands it
  over.

Pure module, standard library only: no network, no files, no clock.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from agent_guest.catalog import ModelPolicy, policy_from

CLAUDE_CODE = "claude-code"
CODEX_APP_SERVER = "codex-app-server"
ANTIGRAVITY_CLI = "antigravity-cli"
UNAVAILABLE = "combination_unavailable"
"""The failure of a session whose combination cannot run here (ADR-1027): detail ``device_runtime``, ``credential``,
``relay`` or ``feature_off``."""
DETAIL_RELAY = "relay"
DETAIL_DEVICE_RUNTIME = "device_runtime"
PLAINTEXT_FIELDS = frozenset({"upstream_base_url", "auth_header", "auth_value", "extra_headers"})
"""Fields of a plaintext provider credential (``guest/session-credential.request.json``): never accepted for a
relay-only session."""
RELAY_FIELDS = frozenset({"relay_url", "sealed_grant", "access", "models_allowed"})
GRANT_RE = re.compile(r"[A-Za-z0-9._~+/=-]{16,8192}")
SEALED_RE = re.compile(r"[A-Za-z0-9_-]{16,16384}")
# Headers the session may never pass on to the relay: its own credential in every form a client sends one, transport
# and hop-by-hop headers (RFC 9110 section 7.6.1).
STRIPPED_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-goog-api-key",
        "cookie",
        "host",
        "content-length",
        "connection",
        "accept-encoding",
        "transfer-encoding",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "proxy-authorization",
        "proxy-connection",
        "expect",
    }
)
WIRES: Mapping[str, str] = {"openai": "openai-responses", "google": "gemini"}
"""Family -> wire of the central relay's registry (ADR-1027 section 7, ADR-538 section 3a)."""


class RelayError(ValueError):
    """A provisioning or program the guest refuses; ``code`` and, for ``combination_unavailable``, ``detail``."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}:{detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Program:
    name: str
    family: str
    relay_only: bool


PROGRAMS: Mapping[str, Program] = {
    CLAUDE_CODE: Program(CLAUDE_CODE, "claude", relay_only=False),
    CODEX_APP_SERVER: Program(CODEX_APP_SERVER, "openai", relay_only=True),
    ANTIGRAVITY_CLI: Program(ANTIGRAVITY_CLI, "google", relay_only=True),
}
RELAY_FAMILIES = frozenset(program.family for program in PROGRAMS.values() if program.relay_only)


def program_of(name: object) -> Program:
    """The program of a session; absent (``None``) is the first program, anything unknown is refused."""
    if name is None:
        return PROGRAMS[CLAUDE_CODE]
    found = PROGRAMS.get(name) if isinstance(name, str) else None
    if found is None:
        raise RelayError("request_invalid")
    return found


class GrantOpener(Protocol):
    """P3's boot key (ADR-538 section 3): opens a grant sealed to it for exactly one session, else raises
    ``ValueError``."""

    def open(self, sealed: str, session_id: str) -> str: ...


_OPENER_LOCK = threading.Lock()
_OPENER: list[GrantOpener] = []


def install_opener(opener: GrantOpener | None) -> None:
    """Hand over the boot key's opener (P3) or remove it (``None``); nothing in this stand calls it with one."""
    with _OPENER_LOCK:
        _OPENER.clear()
        if opener is not None:
            _OPENER.append(opener)


def opener() -> GrantOpener | None:
    with _OPENER_LOCK:
        return _OPENER[0] if _OPENER else None


@dataclass(frozen=True, repr=False)
class RelayCredential:
    """An opened session grant and the relay's address; the gateway's upstream for a relay-only session."""

    scheme: str
    host: str
    port: int | None
    base_path: str
    family: str
    grant: str
    policy: ModelPolicy

    def __repr__(self) -> str:
        return f"RelayCredential(family={self.family!r}, relay={self.scheme}://{self.host}, grant=<redacted>)"

    @property
    def wire(self) -> str:
        return WIRES[self.family]

    def upstream_headers(self, incoming: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
        pairs = list(incoming)
        hop = {
            token.strip().lower() for name, value in pairs if name.lower() == "connection" for token in value.split(",")
        }
        out = [
            (name, value)
            for name, value in pairs
            if name.lower() not in STRIPPED_HEADERS
            and name.lower() not in hop
            and "\r" not in value
            and "\n" not in value
        ]
        out.append(("Authorization", f"Bearer {self.grant}"))
        return out


def refuse_plaintext(body: Mapping[str, Any]) -> None:
    """``plaintext_refused`` for any field of a plaintext provider credential (module docstring)."""
    if PLAINTEXT_FIELDS & set(body):
        raise RelayError("plaintext_refused")


def parse_relay(
    body: Mapping[str, Any], family: str, session_id: str, opener: GrantOpener | None = None
) -> RelayCredential:
    """The relay credential of a relay-only session's provisioning (module docstring)."""
    refuse_plaintext(body)
    if family not in RELAY_FAMILIES:
        raise RelayError("request_invalid")
    if set(body) != RELAY_FIELDS:
        raise RelayError("request_invalid")
    sealed, url = body["sealed_grant"], body["relay_url"]
    if not isinstance(sealed, str) or not SEALED_RE.fullmatch(sealed) or not isinstance(url, str):
        raise RelayError("request_invalid")
    target = urlsplit(url)
    try:
        port = target.port
    except ValueError:
        raise RelayError("request_invalid") from None
    loopback = target.hostname in ("127.0.0.1", "localhost", "::1")
    if (
        target.scheme not in ("https", "http")
        or (target.scheme == "http" and not loopback)
        or target.username is not None
        or target.password is not None
        or target.query
        or target.fragment
        or not target.hostname
    ):
        raise RelayError("request_invalid")
    if opener is None:
        raise RelayError(UNAVAILABLE, DETAIL_RELAY)
    try:
        grant = opener.open(sealed, session_id)
    except ValueError:
        raise RelayError(UNAVAILABLE, DETAIL_RELAY) from None
    if not isinstance(grant, str) or not GRANT_RE.fullmatch(grant):
        raise RelayError(UNAVAILABLE, DETAIL_RELAY)
    return RelayCredential(
        scheme=target.scheme,
        host=target.hostname,
        port=port,
        base_path=target.path.rstrip("/"),
        family=family,
        grant=grant,
        policy=policy_from(body),
    )
