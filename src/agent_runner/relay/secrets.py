"""The operator's secrets at the central executor (rule E-62, ADR-538 sections 2, 5 and 7 item 4, step P3; 04-crypto.md
section 4.15e).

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

The image builds of the CI controller's loop (ADR-538 section 4c point 1, step P4, question Q3) add two kinds, held
here for the credential steps of the builds the hub orders:

- `registry_token` - the token of a registry with its account and the host of its token service, by the registry host
  (`registry_token`);
- `github_app` - the private key of a GitHub App with the App's numeric ID, by the App's slug (`github_app`);
- `image_signing` - the ECDSA P-256 key the executor signs the digest of an external rule's image with, by the name
  the rule's `signing` gives (`image_signing`; ADR-538 section 4c, amendment of #1632).

Every body of these kinds names `recipients` 1 - sealed to exactly this one executor - and a body that names another
number is refused (`build_secret_recipients`, the DFX credential policy). A body of either kind that does not fit is
refused when it is opened (`secretformat.body_refusal`, the operator's own
check, with its code as the reason). The build rules are no central secrets: they are root-signed records at the hub
(`agent_runner.crypto.centralsecrets.buildrule`).

`verify_open(root, device, kem, item)` checks the root's signature, the recipient and the form and opens the body;
anything else is refused with its reason and logged by ID. `CentralSecrets` holds the newest opened version of every
secret; a removed secret (`secret: null`) is held as removed. It numbers every read of the hub's answer (`begin`) and
records the newest one it took (`answered`), so a step of an image build tells a record the hub does not hold from an
answer it has not read yet (`settled`): none after a restart, or one older than the order.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.centralsecrets import secretformat
from agent_runner.crypto.encoding import P, b64u_decode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_verify_b64u

TARGET = "/v1/device/central-secrets"
LABEL = b"central-secret\x00"
LABEL_SIG = b"central-secret-sig\x00"
MODEL_KEY, MANAGEMENT_KEY, SUBSCRIPTION = "platform_model_key", "platform_management_key", "operator_subscription"
REGISTRY, APP, SIGNING = secretformat.REGISTRY_TOKEN, secretformat.GITHUB_APP, secretformat.IMAGE_SIGNING
KINDS = {
    MODEL_KEY: "platform",
    MANAGEMENT_KEY: "management",
    SUBSCRIPTION: None,
    REGISTRY: None,
    APP: None,
    SIGNING: None,
}
BUILD_KINDS = frozenset({REGISTRY, APP, SIGNING})
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
FIELD_NAMES = frozenset({"created_at", "device", "id", "kind", "name", "version"})
ITEM_NAMES = FIELD_NAMES | {"sealed", "sig"}
INVALID, SIGNATURE, RECIPIENT, UNOPENED = "invalid", "signature", "recipient", "unopened"
RECIPIENTS = "build_secret_recipients"
"""The refusal of a body of the image builds that names another number of recipients than one: the DFX credential
policy allows a renewable value exactly once, for exactly one recipient (ADR-538 section 4c point 1)."""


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
    """The secret: a token, a key or (`github_app`) a private key in PEM form."""
    owner: str | None = None
    expires_at: str | None = None
    username: str | None = None
    """`registry_token`: the account the token belongs to."""
    token_host: str | None = None
    """`registry_token`: the host of the registry's token service."""
    app_id: int | None = None
    """`github_app`: the App's numeric ID."""

    def __repr__(self) -> str:
        return f"Opened(kind={self.kind!r}, name={self.name!r}, version={self.version}, value=<redacted>)"

    @property
    def removed(self) -> bool:
        """The operator removed the secret (module docstring)."""
        return self.value is None


def _fields(item: Mapping[str, Any]) -> dict[str, Any]:
    fields = {name: item[name] for name in FIELD_NAMES}
    kind, name, version = fields["kind"], fields["name"], fields["version"]
    if kind not in KINDS or not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Refused(INVALID)
    if KINDS[kind] is not None and name != KINDS[kind]:
        raise Refused(INVALID)
    if kind == REGISTRY and secretformat.HOST_RE.fullmatch(name) is None:
        raise Refused(INVALID)
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= 2**31 - 1:
        raise Refused(INVALID)
    if not all(isinstance(fields[key], str) and is_uuid7(fields[key]) for key in ("id", "device")):
        raise Refused(INVALID)
    if not isinstance(fields["created_at"], str) or not TIME_RE.fullmatch(fields["created_at"]):
        raise Refused(INVALID)
    return fields


def _build_body(fields: Mapping[str, Any], body: object) -> Opened:
    """The opened secret of a kind of the image builds (module docstring); `Refused` with the operator's code."""
    kind = str(fields["kind"])
    refusal = secretformat.body_refusal(kind, body)
    if refusal == RECIPIENTS:
        raise Refused(RECIPIENTS)  # a second copy of a renewable value is never taken (module docstring)
    if refusal is not None:
        raise Refused(refusal)
    assert isinstance(body, dict)  # `body_refusal` takes only a mapping, and JSON gives a dict
    opened = Opened(fields["id"], kind, fields["name"], fields["version"], None)
    secret = body["secret"]
    if secret is None:
        return opened
    if kind == APP:
        return replace(opened, value=secret, app_id=body["app_id"])
    if kind == SIGNING:
        return replace(opened, value=secret)
    return replace(opened, value=secret, username=body["username"], token_host=body["token_host"])


def _json(plaintext: bytes) -> object:
    try:
        return json.loads(plaintext)
    except (ValueError, UnicodeDecodeError):
        raise Refused(INVALID) from None


def _body(kind: str, body: object) -> tuple[str | None, str | None, str | None]:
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
    body = _json(plaintext)
    if fields["kind"] in BUILD_KINDS:
        return _build_body(fields, body)
    secret, owner, expires = _body(fields["kind"], body)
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
    asked: int = 0
    """The number of the newest read of the hub's answer this daemon began (`begin`); 0 before the first."""
    answered: int = 0
    """The number of the newest read whose answer was taken (`take`); 0 while this daemon took no answer of the hub."""
    needed: dict[str, int] = field(default_factory=dict)
    """Build ID -> the number of the newest read begun when a step of that build first missed a record (`settled`)."""

    def begin(self) -> int:
        """Number a read of the hub's answer that begins now (`refresh`)."""
        self.asked += 1
        return self.asked

    def settled(self, build: str) -> bool:
        """A read the daemon began after a step of `build` first missed a record has answered: only then does the
        answer tell that the hub holds no such record. Before it, the answer held is none (after a restart) or older
        than the order, and may lack a record the operator stored just before it."""
        first = self.needed.setdefault(build, self.asked)
        return self.answered > first

    def keep(self, builds: Iterable[str]) -> None:
        """Forget the builds no longer ordered (`settled`)."""
        wanted = set(builds)
        self.needed = {build: first for build, first in self.needed.items() if build in wanted}

    def take(self, items: Iterable[object], read: int | None = None) -> None:
        """Take the hub's answer of the read numbered `read` (`begin`; None: a read that begins now): a higher version
        replaces the one held; a refused item is logged once."""
        number = self.begin() if read is None else read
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
        self.answered = max(self.answered, number)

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

    def _present(self, kind: str, name: str) -> Opened | None:
        found = self.held.get((kind, name))
        return None if found is None or found.removed else found

    def registry_token(self, host: str) -> Opened | None:
        """The token of the registry `host` with its account and token host (module docstring), None without one."""
        return self._present(REGISTRY, host)

    def github_app(self, slug: str) -> Opened | None:
        """The private key and the ID of the GitHub App `slug` (module docstring), None without one."""
        return self._present(APP, slug)

    def image_signing(self, name: str) -> Opened | None:
        """The image signing key `name` of the external image rules (module docstring), None without one."""
        return self._present(SIGNING, name)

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
    number = found.begin()
    answer = await hub.request("GET", TARGET, None)
    items = answer.get("secrets") if isinstance(answer, Mapping) else None
    if isinstance(items, list):  # an answer out of form is no answer: it tells nothing of a missing record
        found.take(items, number)
