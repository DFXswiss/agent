"""The approved release this device should install, between the hub and the device's own update service (ADR-1821
section 14): the runner carries the order and the result, it decides and installs nothing.

Every `PERIOD_S` seconds the daemon task `release_update` asks the hub (`GET /v1/device/release-update`) and keeps the
answer byte for byte the same as `$AGENT_RUNNER_HOME/release/order.json`, or no file when the hub names no update. The
root-owned service `swiss.dfx.agent-runner.update` (`scripts/release/self_update.py`) reads that file, trusts nothing in
it and leaves its result as `result.json` beside its own configuration. The runner posts a result only when it belongs
to exactly the order it wrote (`order`, the digest of the file, or once it started `request`), each state once
(`POST /v1/device/release-update/report`). The time of the file says when the hub named the order last: the service
leaves one the hub does not confirm any more. A device without the service reports `service_missing`, so the rollout
stops with that reason instead of waiting. A hub that does not answer changes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.github import events
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/release-update"
REPORT = "/v1/device/release-update/report"
PERIOD_S = 60.0
OPEN_S = 15.0
"""The period while the hub names an update."""
SERVICE = Path("/Library/Application Support/DFXAgentRunner/update")
"""The directory of the update service (`scripts/release/runner_update.py`, `UPDATE_BASE`)."""
ORDER = Path("release/order.json")
"""The order below the runner's home (`runner_update.UPDATE_ORDER`)."""
MISSING = {"state": "failed", "reason": "service_missing", "exit": None, "runner": None}
NOT_READY = {**MISSING, "reason": "service_not_ready"}
"""The service cannot trust or read its own files (`not-ready` beside them)."""
MAX_RESULT = 262_144


@dataclass
class Courier:
    """The last report the hub took (the request and the state) and the event that ends the pause."""

    service: Path = SERVICE
    reported: tuple[str, str] | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.release_update {text}\n")
    context.log.flush()


def keep(path: Path, content: bytes | None) -> None:
    """Make `path` hold exactly `content` in one step, with the time of this confirmation; None: no such file."""
    if content is None:
        path.unlink(missing_ok=True)
        return
    try:
        if path.read_bytes() == content:
            os.utime(path)
            return
    except FileNotFoundError:
        pass
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = path.with_name(f".{path.name}.new")
    fresh.write_bytes(content)
    os.replace(fresh, path)


def result(service: Path, digest: str, request: Any) -> Mapping[str, Any] | None:
    """What the service says of the order with `digest`, or of `request` once it started it (a passkey withdrawn
    meanwhile changes the order, not the update): None while it says nothing yet."""
    if not (service / "config.json").exists():
        return MISSING
    try:
        with (service / "result.json").open("rb") as opened:
            found = json.loads(opened.read(MAX_RESULT))
    except (OSError, ValueError):
        found = None
    if isinstance(found, dict) and (found.get("order") == digest or found.get("request") == request):
        return {name: found.get(name) for name in MISSING}
    return NOT_READY if (service / "not-ready").exists() else None


async def deliver(context: Any, courier: Courier) -> float:
    """One round (module docstring); the seconds until the next one."""
    sync = runtime(context)
    if sync is None:
        return PERIOD_S
    update = (await sync.client.request("GET", TARGET)).get("update")
    order = Path(context.config.home) / ORDER
    if not isinstance(update, dict):
        await asyncio.to_thread(keep, order, None)
        return PERIOD_S
    content = json.dumps(update, sort_keys=True).encode("utf-8")
    await asyncio.to_thread(keep, order, content)
    digest = hashlib.sha256(content).hexdigest()
    found = await asyncio.to_thread(result, courier.service, digest, update["request"])
    if found is not None and courier.reported != (update["request"], found["state"]):
        await sync.client.request("POST", REPORT, {"request": update["request"], **found})
        courier.reported = (update["request"], found["state"])
        _line(context, f"state={found['state']} reason={found['reason'] or '-'}")
    return OPEN_S


async def run(context: Any, courier: Courier | None = None) -> None:
    """The daemon task: one round every period (module docstring)."""
    courier = courier or Courier()
    while not context.stopping.is_set():
        period = PERIOD_S
        try:
            period = await deliver(context, courier)
        except HubRefusal as refused:  # 403: an organization's own device
            period = events.REFUSED_S if refused.status == 403 else PERIOD_S
            _line(context, f"refused status={refused.status}")
        except HubTransportError as failed:
            _line(context, f"failed reason={failed.reason}")
        except Exception as error:
            _line(context, f"crashed error={type(error).__name__}")
        await events.until(context, courier.wake, period)
        courier.wake.clear()
