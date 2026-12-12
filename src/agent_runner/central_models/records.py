"""The model-access records at the central executor (ADR-1027; ADR-538 section 1, "sealed to the central executor").

- `central(context)` - this process is a central executor by the rule of the relay (`agent_runner.relay.tasks`: the
  relay's settings and a central certificate that verifies under the root key and names this device with its own keys,
  `central.role.current` - never a setting alone); every other function refuses on any other device (`NotCentral`)
  before it reads.
- `fetch` - `GET /v1/device/model-credentials/{owner}/{kind}`; the hub answers only a valid central executor the record
  is sealed to (`404`: none, `403`: no central executor).
- `open_record` - the record's owner and kind, the author's key from the verified logs (`credentials.cache.author_key`:
  the owner, the owner's agent, or a certified platform device - a central executor storing a login), the signature,
  then the content key of this device's entry opened with its own X25519 key (`crypto.central_credential.open_`).
- `opened` - fetch and open; `Unavailable` with `missing` or `invalid`.
- `secret` - the value a provider takes: `key` of an API key record, `token` of a subscription record.
- `executors` - the central executors to seal to, from the valid central certificates of the desired state (`central.
  certificates`, ADR-538 step P1): each verified under the platform root key, its device certified in the verified
  platform log at or before the certificate's `seq`, its X25519 key taken from that log - never from the hub.
- `store` - a login's result sealed to those executors, signed by this device and written for the owner's active
  `model.login` (`PUT /v1/device/model-credentials/{owner}/{kind}`).

Nothing here keeps a record: it lives in memory for the one use.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

from agent_runner.credentials.cache import author_key
from agent_runner.crypto import central as central_cert
from agent_runner.crypto import central_credential as fmt
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.orgs.book import book_for
from agent_runner.sync.http import HubRefusal
from agent_runner.sync.runtime import runtime

API_KEY_KINDS = frozenset({fmt.OPENAI_API_KEY, fmt.GOOGLE_API_KEY})
SUBSCRIPTION_KINDS = frozenset({fmt.OPENAI_SUBSCRIPTION, fmt.GOOGLE_SUBSCRIPTION})


class NotCentral(Exception):
    """This device is no central executor: nothing of these records is read, checked or written here."""


class Unavailable(Exception):
    """The record cannot be used: `missing` (none, or not sealed to this executor) or `invalid` (it does not verify or
    open)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def central(context: Any) -> bool:
    """This process runs as a central executor (module docstring): the relay's own check, so the records and the relay
    never disagree about the role."""
    from agent_runner.central import role  # noqa: PLC0415 - the role reads the session service, which imports areas
    from agent_runner.relay import tasks  # noqa: PLC0415 - the relay's task imports this module

    return tasks.configured(context) and role.current(context)


def _require_central(context: Any) -> None:
    if not central(context):
        raise NotCentral()


def _path(owner: str, kind: str) -> str:
    return f"/v1/device/model-credentials/{owner}/{kind}"


async def fetch(context: Any, owner: str, kind: str) -> dict[str, Any] | None:
    """The owner's sealed record of `kind`, None after a `404`; other refusals propagate."""
    _require_central(context)
    sync = runtime(context)
    if sync is None:
        raise Unavailable("missing")
    try:
        answer = await sync.client.request("GET", _path(owner, kind))
    except HubRefusal as refusal:
        if refusal.status == 404:
            return None
        raise
    record = answer.get("record")
    return cast(dict[str, Any], record) if isinstance(record, dict) else None


def open_record(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
    """The checked body of the record (module docstring); `Unavailable("invalid")` for anything else."""
    _require_central(context)
    header = record.get("header") if isinstance(record, dict) else None
    if not isinstance(header, dict) or header.get("owner") != owner or header.get("kind") != kind:
        raise Unavailable("invalid")
    identity = context.identity
    try:
        key = author_key(context, book_for(context), owner, str(header.get("author")))
        plain = fmt.open_(record, key, device=identity.device.device_id, device_kem=identity.keys.kem_key())
    except (CryptoError, KeyError, ValueError):
        raise Unavailable("invalid") from None
    try:
        body = json.loads(plain)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise Unavailable("invalid")
    return body


async def opened(context: Any, owner: str, kind: str) -> dict[str, Any]:
    """Fetch and open the owner's record of `kind` (module docstring)."""
    _require_central(context)
    record = await fetch(context, owner, kind)
    if record is None:
        raise Unavailable("missing")
    return open_record(context, owner, kind, record)


def secret(kind: str, body: dict[str, Any]) -> str | None:
    """The value a provider takes, None when the body holds none."""
    found = body.get("key" if kind in API_KEY_KINDS else "token")
    return found if isinstance(found, str) and found else None


def expired(body: dict[str, Any], now: datetime) -> bool:
    """A subscription body whose `expires_at` lies in the past (a body without one does not expire)."""
    value = body.get("expires_at")
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    return moment <= now


def executors(context: Any, certificates: object) -> dict[str, bytes]:
    """The central executors to seal to (module docstring), by device; certificates that do not verify are left out."""
    _require_central(context)
    root = getattr(context.config, "platform_root_key", None)
    platform = book_for(context).platform_state
    found: dict[str, bytes] = {}
    if not isinstance(root, str) or platform is None or not isinstance(certificates, list):
        return found
    for certificate in certificates:
        try:
            body = central_cert.verify_certificate(b64u_decode(root), certificate)
        except CryptoError:
            continue
        device = cast(str, body["device"])
        since = platform.devices.get(device)
        if since is None or platform.status(device) != CERTIFIED or since > cast(int, body["seq"]):
            continue
        found[device] = b64u_decode(platform.certifications[since].kem)
    return found


async def store(
    context: Any,
    *,
    owner: str,
    kind: str,
    body: dict[str, Any],
    request_id: str,
    certificates: object,
    now: datetime | None = None,
) -> int:
    """Seal a login's result to the central executors and write it for the owner's `model.login` (module
    docstring); the version stored. `Unavailable("missing")` without an executor to seal to."""
    _require_central(context)
    recipients = executors(context, certificates)
    if not recipients:
        raise Unavailable("missing")
    current = await fetch(context, owner, kind)
    header = current.get("header") if isinstance(current, dict) else None
    version = int(header["version"]) if isinstance(header, dict) else 0
    record_id = str(header["id"]) if isinstance(header, dict) else uuid7()
    identity = context.identity
    moment = now or datetime.now(UTC)
    record = fmt.seal(
        id=record_id,
        owner=owner,
        kind=kind,
        version=version + 1,
        author=identity.device.device_id,
        ts=moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z",
        recipients=recipients,
        body=json.dumps(body, separators=(",", ":"), sort_keys=True).encode(),
        signer=identity.keys.signing_key(),
    )
    sync = runtime(context)
    if sync is None:
        raise Unavailable("missing")
    answer = await sync.client.request(
        "PUT", _path(owner, kind), {"record": record, "expected_version": version, "request_id": request_id}
    )
    return int(cast(int, answer["version"]))
