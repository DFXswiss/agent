"""The session grant of the central model relay, opened in the control process (ADR-538 section 3a; 04-crypto.md
section 4.15c).

The runner provisions a session on a platform device with the relay form of ``PUT /v1/sessions/{id}/credential``:
``{relay: {grant_id, sealed}, access, models_allowed, provider_allowlist?, budget?}``. ``sealed`` is the grant document
sealed by the central executor to this guest's boot key (step P3 part 1, ``bootkey.BootKey``), so the runner cannot
read the token. The control process opens it here and hands the API process a credential of the former form, whose
upstream is the relay and whose header carries the grant token:

- ``open_grant(boot_key, session_id, grant_id, sealed) -> Grant`` - ``GrantStale`` when the boot key of this start
  cannot open it (a grant sealed to the key of an earlier start; the runner reports the current key and waits for a
  new grant), ``GrantInvalid`` for a document of another session, another grant ID, another version or form;
- ``credential_body(grant, body)`` - the provisioning body of the former form for the gateway
  (``gateway_credentials.parse_credential``): ``upstream_base_url`` ``<relay>/<wire>``, ``auth_header``
  ``authorization``, ``auth_value`` ``Bearer <token>``, no extra header, and the policy fields of the request. The
  gateway adds no provider header to it (``relay: true``): the injection is the relay's.

The token lives in memory only (the hand-off slot, then the API process's credential store), as a credential does.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any

from agent_guest.bootkey import BootKey, BootKeyError

P = b"agent.dfx.swiss/v1/"
INFO = P + b"relay-grant\0"
VERSION = 1
KEYS = frozenset(
    {"device_id", "executor", "family", "grant_id", "issued_at", "relay", "session_id", "token", "v", "wire"}
)
WIRE_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
RELAY_RE = re.compile(r"(https://[!-~]+|http://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?(/[!-~]*)?)")
POLICY_FIELDS = ("access", "models_allowed", "provider_allowlist", "budget")


class GrantStale(Exception):
    """The boot key of this start cannot open the grant."""


class GrantInvalid(Exception):
    """The grant opened, but its document is not one for this session."""


@dataclass(frozen=True, repr=False)
class Grant:
    """An opened grant; ``token`` only in memory."""

    grant_id: str
    session_id: str
    relay: str
    wire: str
    token: str

    def __repr__(self) -> str:
        return f"Grant(grant_id={self.grant_id!r}, relay={self.relay!r}, token=<redacted>)"


def info(session_id: str) -> bytes:
    return INFO + session_id.encode("ascii")


def _bytes(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text) or len(text) % 4 == 1:
        raise GrantInvalid
    # the alphabet and the length are checked: the padded text always decodes
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def open_grant(boot_key: BootKey, session_id: str, grant_id: str, sealed: str) -> Grant:
    """The grant of ``session_id`` (module docstring); ``boot_key`` is the key of this start of the control process
    (``ControlContext.boot_key``), whose ``open(info, sealed)`` answers ``hpke_short`` or ``decrypt_failed``."""
    raw = _bytes(sealed)
    try:
        plaintext = boot_key.open(info(session_id), raw)
    except BootKeyError:
        raise GrantStale from None
    try:
        document = json.loads(plaintext)
    except (ValueError, UnicodeDecodeError):
        raise GrantInvalid from None
    if not isinstance(document, dict) or set(document) != KEYS or document.get("v") != VERSION:
        raise GrantInvalid
    if document.get("session_id") != session_id or document.get("grant_id") != grant_id:
        raise GrantInvalid
    relay, wire, token = document.get("relay"), document.get("wire"), document.get("token")
    if not isinstance(relay, str) or not RELAY_RE.fullmatch(relay) or len(relay) > 2000:
        raise GrantInvalid
    if not isinstance(wire, str) or not WIRE_RE.fullmatch(wire):
        raise GrantInvalid
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise GrantInvalid
    return Grant(grant_id, session_id, relay.rstrip("/"), wire, token)


def credential_body(grant: Grant, body: dict[str, Any]) -> dict[str, Any]:
    """The provisioning of the former form for the gateway (module docstring)."""
    found: dict[str, Any] = {
        "upstream_base_url": f"{grant.relay}/{grant.wire}",
        "auth_header": "authorization",
        "auth_value": f"Bearer {grant.token}",
        "extra_headers": [],
        "relay": True,
    }
    for name in POLICY_FIELDS:
        if name in body:
            found[name] = body[name]
    return found
