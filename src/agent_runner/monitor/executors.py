"""Executors of a monitor's operations (ADR-940 sections 2, 4 and 8, P2; `<area>/executors.py:EXECUTORS`).

The hub decides; this device seals, opens and carries (rule E-76, ADR-820). The workgroup key is the one the device
already holds for the task's events (`agent_runner.monitor.seal`); no new credential reaches it (rule E-62).

- `monitor.set_check {path, interpreter?}`: the guest reads the file in the session's workspace (at most 256 KiB,
  `POST /v1/sessions/{id}/monitor/check`). The key salt is the one of version 1 of the task's check (read and opened);
  without a version 1 the device draws 32 random bytes and says so (`first`). The check is sealed under the
  workgroup's newest key and stored at the hub as its next version (`PUT /v1/device/tasks/{task}/monitor/check`), which
  answers its number. A version 1 written meanwhile by another operation (`409 conflict` `check_exists`) is retried:
  the next attempt reads it and seals with its salt. Result `{version, size, sha256}` (the SHA-256 of the sealed bytes,
  the hub's plaintext of it).
- `monitor.result {run_id}`: the run of the session's task, its outcome and error code, and the hits and note of its
  opened result (a failed run may have none). Result `{run_id, outcome, error_code, hits, note}`.
- `monitor.mute {key, hours?, ack?}`: the key becomes its digest under the check's salt (only the device can, ADR-940
  section 7); the hub mutes or acknowledges the hit (`PUT .../monitor/mutes/{digest}`). Result `{acked, muted_until}`.
- `monitor.configure {interval_s}`: `PUT .../monitor/interval`. Result `{interval_s}`.

Refusals: a hub that cannot be reached, answers `429` or `5xx` is `hub_unreachable` (retried by the pipeline); its
`404` is `not_found` (no such run, no hit of the key, or the operation no longer open); `409 monitor_off` (the mode
is off or the task is closed) is `not_found` with `MODE_OFF`, which names both causes; any other refusal
`upstream_error`. A guest that refuses the file keeps the guest's code (`agent_runner.github.snapshot.guest_code`:
`size_exceeded`, `path_invalid`, `not_found`). A part that does not open
here, or a workgroup without a key on this device, is `upstream_error`.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from typing import Any, NoReturn

from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestError
from agent_runner.monitor import parts, seal
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

SCRIPT_MAX = 262_144
MODE_OFF = "The monitor of this task does not run (the mode monitor is off or the task is closed); nothing changed."
NO_CHECK = "The monitor has no check yet; publish it with monitor.set_check first."
NO_HIT = "The monitor has never reported a hit of this key."
UNREACHABLE = "The platform could not reach the hub for the monitor; try again."
NOT_OPENED = "A sealed part of the monitor does not open on this device."
REFUSED = "The hub refused the monitor's operation ({code})."
GUEST_REFUSED = "The session's VM did not hand over the check's file ({code})."


def _hub_failed(refused: HubRefusal | HubTransportError, *, not_found: str | None = None) -> NoReturn:
    if isinstance(refused, HubTransportError) or refused.status == 429 or refused.status >= 500:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
    if refused.status == 404:
        raise OperationFailed("not_found", message=not_found) from None
    if refused.status == 409 and refused.detail.get("reason") == "monitor_off":
        raise OperationFailed("not_found", message=MODE_OFF) from None
    raise OperationFailed("upstream_error", message=REFUSED.format(code=refused.code)) from None


def _sync(ctx: OperationContext) -> SyncRuntime:
    found = runtime(ctx.context)
    if found is None:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE)
    return found


def _scope(ctx: OperationContext) -> parts.Scope:
    return parts.Scope(wg_id=ctx.operation.wg_id, task_id=ctx.operation.task_id)


async def _salt(ctx: OperationContext, sync: SyncRuntime, scope: parts.Scope) -> bytes | None:
    """The salt of version 1 of the task's check, None without one."""
    try:
        first = await parts.read_check(ctx.context, sync, scope, 1)
    except (HubRefusal, HubTransportError) as refused:
        _hub_failed(refused)
    except seal.SealError:
        raise OperationFailed("upstream_error", message=NOT_OPENED) from None
    return None if first is None else first.salt


async def _script(ctx: OperationContext, path: str) -> bytes:
    """The check's file, read by the guest in the session's workspace."""
    try:
        guest = await snapshot.guest_for(ctx.env, ctx.session)
        async with guest:
            answer = await guest.monitor_check(ctx.session.id, path)
    except snapshot.NoGuest:
        raise OperationFailed("upstream_error", retryable=True, message=GUEST_REFUSED.format(code="no_vm")) from None
    except GuestError as error:
        code, retryable = snapshot.guest_code(error)
        raise OperationFailed(code, retryable=retryable, message=GUEST_REFUSED.format(code=code)) from None
    script: bytes | None
    try:
        script = b64u_decode(answer.get("script"))
    except CryptoError:
        script = None
    if not script or len(script) > SCRIPT_MAX:
        raise OperationFailed("upstream_error", message=GUEST_REFUSED.format(code="answer_invalid"))
    return script


async def set_check(ctx: OperationContext) -> dict[str, Any]:
    sync, scope = _sync(ctx), _scope(ctx)
    script = await _script(ctx, str(ctx.params["path"]))
    salt = await _salt(ctx, sync, scope)
    first = salt is None
    plain = seal.check_plain(str(ctx.params.get("interpreter", "python3")), salt or os.urandom(seal.SALT_BYTES), script)
    try:
        async with store_session(ctx.context.pool) as conn:
            epoch, key = await seal.sealing_key(conn, sync.storage_key, scope.wg_id)
    except seal.SealError:
        raise OperationFailed("upstream_error", retryable=True, message=NOT_OPENED) from None
    sealed = seal.seal(key, epoch, plain, kind="check", wg_id=scope.wg_id, task_id=scope.task_id)
    digest = hashlib.sha256(sealed).hexdigest()
    body = {
        "operation_id": ctx.operation.id,
        "sealed": b64u_encode(sealed),
        "sha256": digest,
        "size": len(script),
        "first": first,
    }
    try:
        answer = await parts.put(sync, scope.path("check"), body)
    except HubRefusal as refused:
        if refused.status == 409 and refused.detail.get("reason") == "check_exists":
            raise OperationFailed(
                "upstream_error", retryable=True, message=REFUSED.format(code="check_exists")
            ) from None
        _hub_failed(refused)
    except HubTransportError as failed:
        _hub_failed(failed)
    return {"version": int(answer["version"]), "size": len(script), "sha256": digest}


def _hits(value: Any) -> tuple[list[dict[str, Any]], str | None]:
    """The hits and the note of an opened result (none of a run without one)."""
    if not isinstance(value, dict):
        return [], None
    hits = value.get("hits")
    note = value.get("note")
    return (list(hits) if isinstance(hits, list) else []), (note if isinstance(note, str) else None)


async def result(ctx: OperationContext) -> dict[str, Any]:
    sync, scope = _sync(ctx), _scope(ctx)
    run_id = str(ctx.params["run_id"])
    try:
        run = await parts.read_run(ctx.context, sync, scope, run_id)
    except (HubRefusal, HubTransportError) as refused:
        _hub_failed(refused, not_found="The task's monitor has no such run.")
    except seal.SealError:
        raise OperationFailed("upstream_error", message=NOT_OPENED) from None
    hits, note = _hits(run.result)
    return {"run_id": run_id, "outcome": run.state, "error_code": run.error_code, "hits": hits, "note": note}


async def mute(ctx: OperationContext) -> dict[str, Any]:
    sync, scope = _sync(ctx), _scope(ctx)
    salt = await _salt(ctx, sync, scope)
    if salt is None:
        raise OperationFailed("not_found", message=NO_CHECK)
    digest = seal.digest(salt, str(ctx.params["key"]))
    body: dict[str, Any] = {"operation_id": ctx.operation.id, "ack": bool(ctx.params.get("ack", False))}
    if "hours" in ctx.params:
        body["hours"] = int(ctx.params["hours"])
    try:
        answer = await parts.put(sync, scope.path(f"mutes/{digest}"), body)
    except (HubRefusal, HubTransportError) as refused:
        _hub_failed(refused, not_found=NO_HIT)
    return {"acked": bool(answer["acked"]), "muted_until": answer["muted_until"]}


async def configure(ctx: OperationContext) -> dict[str, Any]:
    sync, scope = _sync(ctx), _scope(ctx)
    body = {"operation_id": ctx.operation.id, "interval_s": int(ctx.params["interval_s"])}
    try:
        answer = await parts.put(sync, scope.path("interval"), body)
    except (HubRefusal, HubTransportError) as refused:
        _hub_failed(refused)
    return {"interval_s": int(answer["interval_s"])}


EXECUTORS: dict[str, Callable[..., Any]] = {
    "monitor.set_check": set_check,
    "monitor.result": result,
    "monitor.mute": mute,
    "monitor.configure": configure,
}
