"""Where the platform key and the management key come from (rule E-62, ADR-538 sections 2, 5 and 7 item 4, step P3).

- On the **central executor** (`relay.tasks.central_secrets`): from the operator's central secrets, never from a file.
  The DFX key issuer and the measurement of the platform key's spend run there.
- On a **runner device of the platform**, once the hub names the function `secrets` in `central.functions` (a valid
  central executor announced `central.secrets`): no management key and no spend key - the device stops issuing DFX
  keys (it announces `dfx_key_state {issuer: false}`, so the hub elects the central executor) and stops measuring the
  spend ("the runner devices stop issuing keys when the desired state says so", ADR-538 section 7 item 4). The
  platform key file stays readable for the direct provisioning of the sessions whose guest has no boot key until their
  VM is replaced (section 4), and goes with the strip (P6, section 6).
- Without a central executor of this function, and on a device of an organization: the files as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner.model.provision import read_platform_key

FUNCTION = "secrets"


def central(desired: Mapping[str, Any] | None) -> bool:
    """The hub names `secrets` among the functions that run centrally now."""
    section = None if desired is None else desired.get("central")
    functions = section.get("functions") if isinstance(section, Mapping) else None
    return isinstance(functions, list) and FUNCTION in functions


def _desired(context: Any) -> Mapping[str, Any] | None:
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the service imports the areas

    service = running_service(context)
    return None if service is None else service.env.desired


def _held(context: Any) -> Any:
    from agent_runner.relay.tasks import central_secrets  # noqa: PLC0415 - the task imports the model area

    return central_secrets(context)


def management_key(context: Any, path: Path | None) -> str | None:
    """The management key of the DFX key issuer on this installation (module docstring)."""
    held = _held(context)
    if held is not None:
        return held.management_key()  # type: ignore[no-any-return]
    if central(_desired(context)):
        return None
    return read_platform_key(path)


def spend_key(context: Any, path: Path | None) -> str | None:
    """The platform key whose spend this installation measures (module docstring)."""
    held = _held(context)
    if held is not None:
        return held.platform_key()  # type: ignore[no-any-return]
    if central(_desired(context)):
        return None
    return read_platform_key(path)
