"""A monitor's sealed parts at the hub, read and opened on this device (ADR-940 sections 2, 3 and 4, P2).

- `read_check(context, sync, scope, version)`: a check version (`GET /v1/device/tasks/{task}/monitor/check/{version}`)
  opened under the workgroup key of its epoch: `Check(interpreter, salt, script)`; None when the hub has no such
  version (`404`).
- `read_run(context, sync, scope, run_id)`: a run (`GET /v1/device/tasks/{task}/monitor/runs/{run}/sealed`) with its
  opened result (`{"hits", "note"}`) and state (`{"state"}`), each None when the run has none.
- `put(sync, path, body)`: a device route of the monitor (the operations' outcomes, the report of a run, a delivered
  wake).

Every failure of the hub passes up as `HubRefusal` / `HubTransportError`; a part that does not open is `SealError`.
Nothing of a part is logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.monitor import seal
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal
from agent_runner.sync.runtime import SyncRuntime


@dataclass(frozen=True)
class Scope:
    """The task a part belongs to and its workgroup."""

    wg_id: str
    task_id: str

    def path(self, tail: str) -> str:
        return f"/v1/device/tasks/{self.task_id}/monitor/{tail}"


@dataclass(frozen=True)
class Check:
    interpreter: str
    salt: bytes
    script: bytes


def sealed_bytes(text: Any) -> bytes:
    """The bytes of a b64u part of the hub's answer (`SealError` `sealed_invalid` for anything else)."""
    raw: bytes | None
    try:
        raw = b64u_decode(text)
    except CryptoError:
        raw = None
    if not raw:
        raise seal.SealError("sealed_invalid")
    return raw


async def opened(context: Any, sync: SyncRuntime, scope: Scope, sealed: bytes, *, kind: str, ref: str = "") -> Any:
    """The value of a sealed part of the scope's task."""
    async with store_session(context.pool) as conn:
        key = await seal.opening_key(conn, sync.storage_key, scope.wg_id, sealed)
    return seal.open_(key, sealed, kind=kind, wg_id=scope.wg_id, task_id=scope.task_id, ref=ref)


async def read_check(context: Any, sync: SyncRuntime, scope: Scope, version: int) -> Check | None:
    """A check version, opened (module docstring)."""
    try:
        answer = await sync.client.request("GET", scope.path(f"check/{version}"))
    except HubRefusal as refused:
        if refused.status == 404:
            return None
        raise
    value = await opened(context, sync, scope, sealed_bytes(answer.get("sealed")), kind="check")
    return Check(*seal.check_parts(value))


@dataclass(frozen=True)
class Run:
    state: str
    error_code: str | None
    result: Any
    kept: Any


async def read_run(context: Any, sync: SyncRuntime, scope: Scope, run_id: str) -> Run:
    """A run with its opened result and state (module docstring)."""
    answer = await sync.client.request("GET", scope.path(f"runs/{run_id}/sealed"))
    result = answer.get("result_sealed")
    kept = answer.get("state_sealed")
    code = answer.get("error_code")
    return Run(
        state=str(answer.get("state")),
        error_code=code if isinstance(code, str) else None,
        result=None
        if result is None
        else await opened(context, sync, scope, sealed_bytes(result), kind="result", ref=run_id),
        kept=None if kept is None else await opened(context, sync, scope, sealed_bytes(kept), kind="state", ref=run_id),
    )


async def put(sync: SyncRuntime, path: str, body: dict[str, Any]) -> dict[str, Any]:
    """A device route of the monitor (module docstring)."""
    answer: dict[str, Any] = await sync.client.request("PUT", path, body)
    return answer
