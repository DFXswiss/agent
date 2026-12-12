"""The operator's secrets at the central executor (rule E-62, ADR-538 sections 2, 5 and 7 item 4, step P3; 04-crypto.md
section 4.15d).

The operator imports its secrets once with `agent-hub platform secret`, sealed to the device key of every central
executor (`agent_hub.central.secretformat`; never to the platform key of ADR-470, which every runner device holds until
P6). The central executor reads its entries from the hub (`GET /v1/device/central-secrets`) and keeps the opened
values in memory only:

- `platform_model_key` - the platform key of DFX access: the relay's credential of the access kind `platform` and the
  key whose spend the central executor measures (`quota.openrouter`);
- `platform_management_key` - the management key of the DFX key issuer, which runs in the central executor
  (`dfxkeys.issuer`);
- `operator_subscription` - a token of the operator's pool. ADR-538 section 2 replaces the token files by further
  subscriptions of the operator with `use: pool`: the central executor writes each into such a record of the
  operator's account (`credentials.subscriptions.store_login`, the platform's own login of the measuring device), named
  by the secret's ID, with the label as its name (`import_pool`). From then on the hub orders it as a subscription of
  the organization (`source: shared`, ADR-788) and the relay serves it from that record; no token file is read.

`verify_open(root, device, kem, item)` checks the root's signature, the recipient and the form and opens the body;
anything else is refused with its reason and logged by ID. `CentralSecrets` holds the newest opened version of every
secret; a removed secret (`secret: null`) is held as removed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_verify_b64u

TARGET = "/v1/device/central-secrets"
LABEL = b"central-secret\x00"
LABEL_SIG = b"central-secret-sig\x00"
MODEL_KEY, MANAGEMENT_KEY, SUBSCRIPTION = "platform_model_key", "platform_management_key", "operator_subscription"
KINDS = {MODEL_KEY: "platform", MANAGEMENT_KEY: "management", SUBSCRIPTION: None}
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
FIELD_NAMES = frozenset({"created_at", "device", "id", "kind", "name", "version"})
ITEM_NAMES = FIELD_NAMES | {"sealed", "sig"}
INVALID, SIGNATURE, RECIPIENT, UNOPENED = "invalid", "signature", "recipient", "unopened"


class Refused(Exception):
    """A central secret this executor does not take; `reason` is the only text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, repr=False)
class Opened:
    """One opened central secret; `value` in memory only (None: removed)."""

    id: str
    kind: str
    name: str
    version: int
    value: str | None
    owner: str | None = None
    expires_at: str | None = None

    def __repr__(self) -> str:
        return f"Opened(kind={self.kind!r}, name={self.name!r}, version={self.version}, value=<redacted>)"


def _fields(item: Mapping[str, Any]) -> dict[str, Any]:
    fields = {name: item[name] for name in FIELD_NAMES}
    kind, name, version = fields["kind"], fields["name"], fields["version"]
    if kind not in KINDS or not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Refused(INVALID)
    if KINDS[kind] is not None and name != KINDS[kind]:
        raise Refused(INVALID)
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= 2**31 - 1:
        raise Refused(INVALID)
    if not all(isinstance(fields[key], str) and is_uuid7(fields[key]) for key in ("id", "device")):
        raise Refused(INVALID)
    if not isinstance(fields["created_at"], str) or not TIME_RE.fullmatch(fields["created_at"]):
        raise Refused(INVALID)
    return fields


def _body(kind: str, plaintext: bytes) -> tuple[str | None, str | None, str | None]:
    try:
        body = json.loads(plaintext)
    except (ValueError, UnicodeDecodeError):
        raise Refused(INVALID) from None
    allowed = {"secret", "owner", "expires_at"} if kind == SUBSCRIPTION else {"secret"}
    if not isinstance(body, dict) or "secret" not in body or not set(body) <= allowed:
        raise Refused(INVALID)
    secret, owner, expires = body["secret"], body.get("owner"), body.get("expires_at")
    if secret is not None and (not isinstance(secret, str) or not TOKEN_RE.fullmatch(secret)):
        raise Refused(INVALID)
    if kind == SUBSCRIPTION and (not isinstance(owner, str) or not is_uuid7(owner)):
        raise Refused(INVALID)
    if expires is not None and (not isinstance(expires, str) or not TIME_RE.fullmatch(expires)):
        raise Refused(INVALID)
    return secret, owner, expires


def verify_open(root_public: bytes, device: str, kem: X25519PrivateKey, item: object) -> Opened:
    """The opened central secret for this executor (module docstring); `Refused` with the reason."""
    if not isinstance(item, Mapping) or set(item) != ITEM_NAMES:
        raise Refused(INVALID)
    fields = _fields(item)
    sealed, sig = item["sealed"], item["sig"]
    if not isinstance(sealed, str) or not isinstance(sig, str):
        raise Refused(INVALID)
    try:
        ed25519_verify_b64u(root_public, sig, P + LABEL_SIG + canonical({**fields, "sealed": sealed}))
    except CryptoError:
        raise Refused(SIGNATURE) from None
    if fields["device"] != device:
        raise Refused(RECIPIENT)
    try:
        plaintext = hpke.open_(kem, P + LABEL + canonical(fields), b64u_decode(sealed))
    except CryptoError:
        raise Refused(UNOPENED) from None
    secret, owner, expires = _body(fields["kind"], plaintext)
    return Opened(fields["id"], fields["kind"], fields["name"], fields["version"], secret, owner, expires)


Store = Callable[[str, str, Mapping[str, object]], Awaitable[int]]
"""`store(owner, record_id, fields)`: write a further subscription (`credentials.subscriptions.store_login`)."""


@dataclass
class CentralSecrets:
    """The newest opened version of every central secret of this executor (module docstring)."""

    root_public: bytes
    device: str
    kem: X25519PrivateKey
    log: Callable[[str], None] = lambda _text: None
    held: dict[tuple[str, str], Opened] = field(default_factory=dict)
    """The opened secret of every `(kind, name)`: the operator's command keeps one secret ID per kind and name and
    renews it with a higher version, so the higher version is the current value."""
    imported: dict[str, int] = field(default_factory=dict)
    """The version of every pool secret written into its record by this daemon."""
    refused: set[tuple[str, int]] = field(default_factory=set)

    def take(self, items: Iterable[object]) -> None:
        """Take the hub's answer: a higher version replaces the one held; a refused item is logged once."""
        for item in items:
            key = (str(item.get("id")), item.get("version")) if isinstance(item, Mapping) else ("?", 0)
            try:
                opened = verify_open(self.root_public, self.device, self.kem, item)
            except Refused as refusal:
                if key not in self.refused:
                    self.refused.add(key)  # type: ignore[arg-type]
                    self.log(f"central_secret_refused id={key[0]} reason={refusal.reason}")
                continue
            known = self.held.get((opened.kind, opened.name))
            if known is None or known.version < opened.version:
                self.held[(opened.kind, opened.name)] = opened

    def _one(self, kind: str) -> str | None:
        found = self.held.get((kind, str(KINDS[kind])))
        return None if found is None else found.value

    def platform_key(self) -> str | None:
        """The platform key of DFX access, None without one."""
        return self._one(MODEL_KEY)

    def management_key(self) -> str | None:
        """The management key of the DFX key issuer, None without one."""
        return self._one(MANAGEMENT_KEY)

    def pool_tokens(self) -> list[Opened]:
        """The pool secrets, in the order the hub listed them."""
        return [item for (kind, _name), item in self.held.items() if kind == SUBSCRIPTION]

    async def import_pool(self, store: Store) -> int:
        """Write every pool secret whose version this daemon has not written yet into the further subscription of
        the operator's account named by its ID (`use: pool`; a removed one with an empty use, so no organization
        takes it any more); the number written. A failed write is logged and tried again by the next pass."""
        written = 0
        for item in self.pool_tokens():
            if self.imported.get(item.id) == item.version or item.owner is None:
                continue
            fields: dict[str, object] = {"name": item.name, "use": {"pool": item.value is not None, "orgs": []}}
            if item.value is not None:
                fields.update({"token": item.value, "kind": "setup_token", "email": None})
                if item.expires_at is not None:
                    fields["expires_at"] = item.expires_at
            try:
                await store(item.owner, item.id, fields)
            except Exception as exc:
                self.log(f"pool_import_failed id={item.id} error={type(exc).__name__}")
                continue
            finally:
                fields.clear()
            self.imported[item.id] = item.version
            written += 1
            self.log(f"pool_imported id={item.id} name={item.name} version={item.version}")
        return written


async def refresh(found: CentralSecrets, hub: Any) -> None:
    """Read this executor's central secrets from the hub (module docstring)."""
    answer = await hub.request("GET", TARGET, None)
    items = answer.get("secrets") if isinstance(answer, Mapping) else None
    found.take(items if isinstance(items, list) else [])
