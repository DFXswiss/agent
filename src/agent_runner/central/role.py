"""Which role this installation has and what the hub says runs centrally (ADR-538 section 1, step P2).

- **The installation** (`installed`): `CENTRAL_EXECUTOR=on` makes this program a central executor - a property of the
  host the operator sets at the installation, like the hub's address. It then announces the central functions it can
  take (`sync.ws.CENTRAL_FEATURES`), provides no VM for sessions and reports no VM capacity (`vm.heartbeat`,
  `Config.pool_size`), so it is no runner device from its first start, before any certificate names it.
- **The hub's word** (`section`, `functions`): the section `central` of the desired state (`GET /v1/device/state`,
  03-api.md section 6.1) names the functions that run centrally now and the valid central certificates.
- **This device's own check** (`executors`, zero trust): a certificate counts only when its signature verifies under
  the configured root key and the platform log this device verified certifies its device now, by a certification made
  at or before the certificate's `seq` (04-crypto.md section 4.15a). The keys of an executor come from that log, never
  from the hub.

Nothing here decides: the role is the installation's, what runs centrally is the hub's flag, and who is a central
executor is the root's signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from agent_runner.crypto import central as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.orgs.book import book_for

MEASUREMENT = "measurement"


@dataclass(frozen=True)
class Executor:
    """A central executor this device verified, with its keys from the verified platform log."""

    device: str
    kem: bytes
    sig: bytes


def installed(context: Any) -> bool:
    """This installation is a central executor (`CENTRAL_EXECUTOR=on`)."""
    return getattr(getattr(context, "config", None), "central_executor", False) is True


def section(desired: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The section `central` of the desired state, empty without one (an older hub)."""
    found = None if desired is None else desired.get("central")
    return found if isinstance(found, Mapping) else {}


def functions(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The functions the hub says run centrally now."""
    listed = section(desired).get("functions")
    return frozenset(item for item in listed if isinstance(item, str)) if isinstance(listed, list) else frozenset()


def executors(context: Any, desired: Mapping[str, Any] | None) -> dict[str, Executor]:
    """The central executors of the desired state that this device's own check confirms (module docstring), by
    device."""
    book = book_for(context)
    state = book.platform_state
    listed = section(desired).get("certificates")
    found: dict[str, Executor] = {}
    if state is None or not isinstance(listed, list):
        return found
    root = b64u_decode(book.root, 32)
    for item in listed:
        try:
            body = crypto.verify_certificate(root, item)
        except CryptoError:
            continue
        device, seq = cast(str, body["device"]), cast(int, body["seq"])
        if state.status(device) != CERTIFIED or state.devices[device] > seq:
            continue
        certified = state.certifications[state.devices[device]]
        found[device] = Executor(device, b64u_decode(certified.kem, 32), b64u_decode(certified.sig, 32))
    return found


def acting(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This installation is a central executor and a valid central certificate names it."""
    return installed(context) and context.identity.device.device_id in executors(context, desired)
