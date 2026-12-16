"""Whether this installation is a central executor and what the hub says runs centrally (ADR-538 section 1, step P2).

- **The hub's word** (`section`, `functions`): the section `central` of the desired state (`GET /v1/device/state`,
  03-api.md section 6.1) names the functions that run centrally now and the valid central certificates.
- **This device's own check** (`executors`, `names`; zero trust, ADR-820 section 3 item 3): a certificate counts only
  when its signature verifies under the configured root key and the platform log this device verified certifies its
  device now, by a certification made at or before the certificate's `seq` (04-crypto.md section 4.15a). The keys of
  an executor come from that log, never from the hub.
- **The role** (`acting`, `current`): this installation is a central executor while a certificate its own check
  confirms names it and the verified platform log certifies it with exactly its own keys. There is no setting of its
  own: the root names the executor, the hub sends the certificate, the device only checks it (ADR-820 section 3).
  While it acts, it reports no VM capacity (`vm.heartbeat`) and keeps no warm VM (`vm.pool.VmEnv.pool_size`); the
  doctor answers `hardware_only` `central_executor` by the same check (`doctor.checks.central_named`). Every runner of
  this release announces what a central executor of it takes (`sync.ws.CENTRAL_FEATURES`); the hub uses that only for
  a device a valid certificate names (`agent_hub.central.store`).

Nothing here decides: what runs centrally is the hub's flag, and who is a central executor is the root's signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from agent_runner.crypto import central as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import CERTIFIED, PlatformState
from agent_runner.orgs.book import book_for

MEASUREMENT = "measurement"
REVOCATION = "revocation"


@dataclass(frozen=True)
class Executor:
    """A central executor this device verified, with its keys and the `seq` of their certification from the verified
    platform log."""

    device: str
    kem: bytes
    sig: bytes
    seq: int


def section(desired: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The section `central` of the desired state, empty without one (an older hub)."""
    found = None if desired is None else desired.get("central")
    return found if isinstance(found, Mapping) else {}


def functions(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The functions the hub says run centrally now."""
    listed = section(desired).get("functions")
    return frozenset(item for item in listed if isinstance(item, str)) if isinstance(listed, list) else frozenset()


def confirmed(root: str, state: PlatformState | None, desired: Mapping[str, Any] | None) -> dict[str, Executor]:
    """The central executors of the desired state that the root key `root` and the verified platform log `state`
    confirm (module docstring), by device."""
    listed = section(desired).get("certificates")
    found: dict[str, Executor] = {}
    if state is None or not isinstance(listed, list):
        return found
    key = b64u_decode(root, 32)
    for item in listed:
        try:
            body = crypto.verify_certificate(key, item)
        except CryptoError:
            continue
        device, seq = cast(str, body["device"]), cast(int, body["seq"])
        if state.status(device) != CERTIFIED or state.devices[device] > seq:
            continue
        at = state.devices[device]
        certified = state.certifications[at]
        found[device] = Executor(device, b64u_decode(certified.kem, 32), b64u_decode(certified.sig, 32), at)
    return found


def executors(context: Any, desired: Mapping[str, Any] | None) -> dict[str, Executor]:
    """The central executors of the desired state that this device's own check confirms, by device."""
    book = book_for(context)
    return confirmed(book.root, book.platform_state, desired)


def names(root: str, state: PlatformState | None, desired: Mapping[str, Any] | None, identity: Any) -> bool:
    """A certificate this check confirms names the device of `identity`, and the verified platform log certifies it
    now with exactly its public keys (`identity.keys.kem_public`, `sig_public`; a device with other keys is another
    installation)."""
    found = confirmed(root, state, desired).get(identity.device.device_id)
    keys = identity.keys
    return found is not None and (found.kem, found.sig) == (
        b64u_decode(keys.kem_public, 32),
        b64u_decode(keys.sig_public, 32),
    )


def acting(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This installation is a central executor now (module docstring): its platform copy is not stopped and a valid
    central certificate names it with its own keys."""
    book = book_for(context)
    if book.org_device or book.platform_stopped is not None:
        return False
    return names(book.root, book.platform_state, desired, context.identity)


def current(context: Any) -> bool:
    """`acting` by the desired state of the last reconcile (`SessionEnv.desired`); False before the first one (no
    session service yet, as on a device that is not enrolled)."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports the VM area

    service = running_service(context)
    desired = None if service is None else service.env.desired
    return desired is not None and acting(context, desired)
