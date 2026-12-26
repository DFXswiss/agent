"""The approved release this device should install, between the hub and the device's own update service (ADR-1821
section 14): the runner carries the order and the result, it decides and installs nothing.

Every `PERIOD_S` seconds the daemon task `release_update` asks the hub (`GET /v1/device/release-update`) and keeps the
answer byte for byte the same as `$AGENT_RUNNER_HOME/release/order.json`, or no file when the hub names no update. The
root-owned service `swiss.dfx.agent-runner.update` (`scripts/release/self_update.py`) reads that file, trusts nothing in
it and leaves its result as `result.json` beside its own configuration. The runner posts a result only when it belongs
to exactly the order it wrote (`order`, the digest of the file, or once it started `request`), each state once
(`POST /v1/device/release-update/report`), also when the hub names no update any more: the service may have started or
refused the order just before. What it asked last lies beside the order (`asked.json`) and stays there, so a runner that
restarted meanwhile still knows whose result it finds; without that file it reports the request the service names
itself. That the service could not read the order counts only when it said so after the runner wrote this order. The
time of the file says when the hub named the order last: the service leaves one the hub does not confirm any more. The
order is taken away before a failure is reported (`withdraw`), so no service starts what the hub calls failed. A
device without the service reports `service_missing`, so the rollout stops with that reason instead of waiting. A hub
that does not answer changes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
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
ASKED = Path("release/asked.json")
"""The order the runner wrote last (`Asked`), kept over its restart and after the order itself is gone."""
MISSING = {"state": "failed", "reason": "service_missing", "exit": None, "runner": None}
NOT_READY = {**MISSING, "reason": "service_not_ready"}
"""The service could not trust or read its own files for some minutes (`self_update.READY`, `not-ready` beside them)."""
MAX_RESULT = 262_144
UNREADABLE = hashlib.sha256(b"").hexdigest()
"""The `order` of a result about an order the service could not read (`self_update.confirmed`)."""


@dataclass(frozen=True)
class Asked:
    """The order the runner wrote last: its request, the digest of the file and since when this one lies there."""

    request: str
    digest: str
    since: float


@dataclass
class Courier:
    """The order written last, the last report the hub took (the request and the state) and the event that ends the
    pause."""

    service: Path = SERVICE
    asked: Asked | None = None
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


def remembered(path: Path) -> Asked | None:
    """What `ASKED` holds; None without a file of its form."""
    try:
        found = json.loads(path.read_bytes())
        return Asked(str(found["request"]), str(found["digest"]), float(found["since"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def stored(service: Path) -> tuple[dict[str, Any], float] | None:
    """The result the service left and the time it wrote it; None without a readable one."""
    try:
        with (service / "result.json").open("rb") as opened:
            found = json.loads(opened.read(MAX_RESULT))
            written = os.fstat(opened.fileno()).st_mtime
    except (OSError, ValueError):
        return None
    return (found, written) if isinstance(found, dict) else None


def said(service: Path, asked: Asked) -> Mapping[str, Any] | None:
    """What the service says of this order, or of its request once it started it (a passkey withdrawn meanwhile changes
    the order, not the update); None while it says nothing of it. That it could not read an order says nothing of a
    request it started before (`ran`), also when this runner restarted since and no longer knows that."""
    found = stored(service)
    if found is None:
        return None
    told, written = found
    ours = told.get("order") == asked.digest or told.get("request") == asked.request
    unread = told.get("order") == UNREADABLE and written > asked.since and told.get("ran") != asked.request
    if ours or unread:
        return {name: told.get(name) for name in MISSING}
    return None


def not_ready(service: Path) -> bool:
    """Whether the service says that it is not ready."""
    try:
        return (service / "not-ready").exists()
    except OSError:
        return False


def result(service: Path, asked: Asked) -> Mapping[str, Any] | None:
    """What to report of the order the hub names: None while there is nothing to say yet."""
    if not (service / "config.json").exists():
        return MISSING
    return said(service, asked) or (NOT_READY if not_ready(service) else None)


def withdraw(order: Path, service: Path, asked: Asked) -> Mapping[str, Any] | None:
    """Take the order away before a failure is reported, which ends the update at the hub for good, and look once more:
    the service starts only an order that still lies there after it wrote `started`, so it either started before, and
    that is reported, or never does. When the failure passed meanwhile, the next round writes the order again."""
    keep(order, None)
    return result(service, asked)


def left(service: Path, asked: Asked | None) -> tuple[str, Mapping[str, Any]] | None:
    """The request and the result to report while the hub names no update: of the order written last, or, when the
    runner knows none, of the request the service names, which it does once it started one."""
    if asked is not None:
        ours = said(service, asked)
        return None if ours is None else (asked.request, ours)
    found = stored(service)
    if found is None or not isinstance(found[0].get("request"), str):
        return None
    return found[0]["request"], {name: found[0].get(name) for name in MISSING}


async def post(context: Any, courier: Courier, client: Any, request: str, found: Mapping[str, Any]) -> None:
    """Report a state once. An unreadable order never ends an update the hub heard something else of, and one the hub
    does not know (404) needs no second try."""
    last = courier.reported
    if last == (request, found["state"]):
        return
    if last is not None and last[0] == request and found["reason"] == "order_unreadable":
        return
    try:
        await client.request("POST", REPORT, {"request": request, **found})
    except HubRefusal as refused:
        if refused.status != 404:
            raise
    courier.reported = (request, found["state"])
    _line(context, f"state={found['state']} reason={found['reason'] or '-'}")


async def deliver(context: Any, courier: Courier) -> float:
    """One round (module docstring); the seconds until the next one."""
    sync = runtime(context)
    if sync is None:
        return PERIOD_S
    update = (await sync.client.request("GET", TARGET)).get("update")
    order, kept = (Path(context.config.home) / name for name in (ORDER, ASKED))
    if courier.asked is None:
        courier.asked = await asyncio.to_thread(remembered, kept)
    if not isinstance(update, dict):
        await asyncio.to_thread(keep, order, None)
        late = await asyncio.to_thread(left, courier.service, courier.asked)
        if late is not None:
            await post(context, courier, sync.client, *late)
        return PERIOD_S
    content = json.dumps(update, sort_keys=True).encode("utf-8")
    request, digest = update["request"], hashlib.sha256(content).hexdigest()
    asked = courier.asked
    if asked is None or (asked.request, asked.digest) != (request, digest):
        asked = Asked(request, digest, time.time())
        # before the order, so the service never answers one the runner would not know after a restart
        await asyncio.to_thread(keep, kept, json.dumps(asdict(asked)).encode("utf-8"))
        courier.asked = asked
    await asyncio.to_thread(keep, order, content)
    found = await asyncio.to_thread(result, courier.service, asked)
    if found is not None and found["state"] == "failed":
        found = await asyncio.to_thread(withdraw, order, courier.service, asked)
    if found is not None:
        await post(context, courier, sync.client, request, found)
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
