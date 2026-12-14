"""A `test.run` of a device short of room runs on a device with room (ADR-631 section 8).

**Session's device** (`copy_for`, called by the operation pipeline before the registration of a `test.run` that passed
its checks): only while the hub sends `capacity_move`. The workspace is exported exactly as the run would get it
(`workvm.manager.export_workspace`: every file with its content and execute bit, without what the hub's rule
`contexts.exclude` of the desired state leaves out of the hub's storage - ADR-072 addendum 2026-12-12: no screenshots,
picture downloads or files the screenshot tools wrote; without the rule, or with a guest that does not know it, nothing
is handed and the run stays here; when the guest reports that the rule left anything out - the manifest's `excluded` -
the run stays here too, so a handed-over run never gets another workspace than the local run), the run's size is
chosen as the run
chooses it (`TestRuns.choose`: the requested size and the resource declaration, ADR-390), and when the device's
admission would start that VM now (`WorkVms.can_start`) nothing is handed: the run stays here. Otherwise the export
and the run's parameters are packed (`objects.pack`: `spec.json` `{params}`, `workspace.tar`), sealed with the key of
the task's workgroup scope and uploaded as an object of kind `workspace` of the session (`objects.upload`); the
registration carries `workspace_copy {object_id, memory_mib}`. Any failure on the way keeps the run here. Whether the
hub handed it (`handed_to`) the pipeline decides from its answer; a handed run is never executed here, its result is
the target's `operation.result` (`operations.results.authored_outcome`).

**Target** (`take`, the reconcile step `handover` for every entry of `handed_runs`): the operation is recorded once
in the device's own operation table (`runner.operation`, its ID, state `accepted`, `checked.handed_in` with the object;
the ID makes a second listing a no-op, also after a restart) and the pipeline executes it as a local run: the
`test.run` executor fetches and verifies the copy (`fetch_export`: the author device's signature, the IDs of the task,
the chunks; decrypted with the workgroup key), runs the command in a fresh VM, stores the log for the task and writes
the run's events and the `operation.result` for the source's session. A restart of the target while the run executes
ends it `failed` (`timeout`, as every operation the pipeline finds `executing`); it is never started again.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.contexts.checkpoint import exclude_rule
from agent_runner.contexts.env import ContextEnv
from agent_runner.handover import objects
from agent_runner.handover.ci import enabled
from agent_runner.handover.objects import HandoverFailed, Owner
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import sync
from agent_runner.workvm.testrun import DEFAULT_TIMEOUT

WORKSPACE_TAR = "workspace.tar"
HANDED_IN = "handed_in"
HANDED_TO = "handed_to"
VM = "handed"
"""The `vm_id` of a handed run's row on the target: no guest waits for its answer there."""


REMOTE_SLACK_S = 7200
"""How long beyond its time limit the session's device waits for a handed run's result: the target's queue, the copy's
download, the log's capture."""
LOST = "The device the run was handed to sent no result within the run's time limit; it is not run again by itself."


NEAR_EXPIRY = timedelta(minutes=25)
"""A handed run accepted this long before the hub's time is not taken: the hub expires an accepted operation after
30 minutes (`agent_hub.operations.jobs.ACCEPTED_LIMIT`), before a fresh VM would be there."""


def near_expiry(decided_at: object, hub_time: object) -> bool:
    """The run was accepted `NEAR_EXPIRY` or more before `hub_time` (both hub times; unknown: not near)."""
    try:
        decided, now = _hub_time(decided_at), _hub_time(hub_time)
    except ValueError:
        return False
    return now - decided >= NEAR_EXPIRY


def _hub_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("time")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


async def cancel(env: Any, runs: Callable[[], Any] | None, operation: str, reason: str) -> None:
    """End a run the hub lists with `cancel` (`task_closed`, `session_ended`, `operation_ended`): one that waits is
    marked, so the executor never starts it; one that runs is cancelled with `reason` (`TestRuns.cancel` with this
    operation alone: another run of the same session on this device keeps running; `runs` gives the device's test
    runs). A run this device never took, or that ended, is left alone."""
    async with env.transaction() as conn:
        found = await records.get(conn, operation)
        if found is not None and found.state == "accepted" and handed_in(found) is not None:
            handed = {**dict(handed_in(found) or {}), "cancel": reason}
            await records.update(conn, operation, checked={**(found.checked or {}), HANDED_IN: handed})
    if found is not None and found.state == "executing" and runs is not None:
        active = runs()
        if active is not None:
            active.cancel(reason=reason, operation_id=operation)
    if found is not None:
        env.log(f"runner.handover run_cancelled operation_id={operation} reason={reason}")


def wait_limit(op: records.Operation) -> float:
    """Seconds after the request a handed run's result may take (its time limit plus `REMOTE_SLACK_S`)."""
    params = (op.checked or {}).get("params", op.params)
    limit = params.get("timeout_seconds") if isinstance(params, Mapping) else None
    seconds = limit if isinstance(limit, int) and not isinstance(limit, bool) else DEFAULT_TIMEOUT
    return float(seconds + REMOTE_SLACK_S)


def bearer(op: records.Operation, at: datetime) -> LocalSession:
    """The stand-in of the source's session a handed run runs for (its IDs only)."""
    return Owner(op.org_id, op.wg_id, op.task_id, op.session_id).bearer(at)


def hub_end(desired: Mapping[str, Any] | None, operation_id: str) -> dict[str, Any] | None:
    """The hub's end of a run this device handed away (`handed_runs_out` of the device state): `state`,
    `error_code`, `result_event_id`; None while it lists none (well-formed entries only)."""
    found = None if desired is None else desired.get("handed_runs_out")
    for item in found if isinstance(found, list) else []:
        if (
            isinstance(item, Mapping)
            and item.get("operation_id") == operation_id
            and item.get("state") in ("succeeded", "failed", "expired")
            and (item.get("result_event_id") is None or isinstance(item.get("result_event_id"), str))
        ):
            return {key: item.get(key) for key in ("state", "error_code", "result_event_id")}
    return None


def handed_to(op: records.Operation) -> str | None:
    """The device the hub handed this device's run to (source side)."""
    found = (op.checked or {}).get(HANDED_TO)
    return found if isinstance(found, str) else None


def handed_in(op: records.Operation) -> Mapping[str, Any] | None:
    """The handover of a run another device handed to this one (target side)."""
    found = (op.checked or {}).get(HANDED_IN)
    return found if isinstance(found, Mapping) else None


async def copy_for(
    runs: Any,
    contexts: ContextEnv | None,
    desired: Mapping[str, Any] | None,
    *,
    env: Any,
    session: LocalSession,
    params: Mapping[str, Any],
) -> dict[str, Any] | None:
    """`workspace_copy` of a `test.run` that is handed over, None when it stays here (module docstring)."""
    if runs is None or contexts is None or not enabled(desired):
        return None
    exclude = exclude_rule(desired)
    if exclude is None:  # the copy goes into the hub's storage: without the hub's rule nothing leaves (ADR-072)
        contexts.line(f"handover_copy_refused session_id={session.id} error=decision_missing cause=contexts.exclude")
        return None
    try:
        return await _copy(runs, contexts, env=env, session=session, params=params, exclude=exclude)
    except OperationFailed:
        return None  # the export or the size failed: the local run fails the same way and says why
    except Exception as error:  # any other failure (the scratch directory, the pack, the key, the admission, the hub)
        contexts.line(f"handover_copy_failed session_id={session.id} error={type(error).__name__}")
        return None


async def _copy(
    runs: Any,
    contexts: ContextEnv,
    *,
    env: Any,
    session: LocalSession,
    params: Mapping[str, Any],
    exclude: Mapping[str, Any],
) -> dict[str, Any] | None:
    async with bulkio.scratch_dir(runs.workvms.deps.scratch, session.task_id) as scratch:  # sealed (ADR-776 2b)
        exported, payload = scratch / "export.tar", scratch / "payload.tar"
        await runs.export(env, session, exported, exclude=exclude)
        left = (await bulkio.run(sync.read_export, exported)).excluded
        if left:  # the handed run would get another workspace than the local one: it stays here
            contexts.line(f"handover_copy_refused session_id={session.id} reason=pictures_left_out excluded={left}")
            return None
        choice = await runs.choose(exported, params)  # the run's cores (`vm_size_invalid` when nothing names them)
        if await runs.workvms.can_start(choice.cpus):
            return None
        await bulkio.run(objects.pack, payload, {"params": dict(params)}, WORKSPACE_TAR, exported)
        owner = Owner(session.org_id, session.wg_id, session.task_id, session.id)
        object_id = await objects.upload(contexts, owner, payload)
    # the RAM the receiving device must have room for: twice the run's cores in GiB (`vm_size`)
    return None if object_id is None else {"object_id": object_id, "memory_mib": runs.memory_mib(choice.cpus)}


async def fetch_export(contexts: ContextEnv, owner: Owner, object_id: str, exported: Path) -> dict[str, Any]:
    """The copy of a handed run into `exported` and its parameters (`OperationFailed` when it cannot be read)."""
    payload = exported.parent / "payload.tar"
    try:
        await objects.fetch(contexts, owner, object_id, payload)
        spec = await bulkio.run(objects.unpack, payload, WORKSPACE_TAR, exported)
    except HandoverFailed as failed:
        raise OperationFailed(
            "upstream_error", message=f"The copy of the workspace could not be read ({failed})."
        ) from None
    finally:
        await bulkio.run(payload.unlink, missing_ok=True)
    params = spec.get("params")
    if not isinstance(params, dict):
        raise OperationFailed("upstream_error", message="The copy of the workspace names no run.")
    return params


async def take(
    env: Any, item: Mapping[str, Any], *, hub_time: object = None, runs: Callable[[], Any] | None = None
) -> bool:
    """Record a run of `handed_runs` once (module docstring); True when it is new. A run listed with `cancel` is
    never taken and, when this device has it, ends (`cancel`); a new one whose acceptance (`decided_at`) lies
    `NEAR_EXPIRY` or more before the hub's time is not taken: the hub expires it before its VM would be there."""
    reason = item.get("cancel")
    if isinstance(reason, str) and isinstance(item.get("operation_id"), str):
        await cancel(env, runs, str(item["operation_id"]), reason)
        return False
    if near_expiry(item.get("decided_at"), hub_time):
        env.log(f"runner.handover run_skipped operation_id={item.get('operation_id')} reason=near_expiry")
        return False
    ids = [item.get(key) for key in ("operation_id", "session_id", "task_id", "wg_id", "object_id")]
    if not all(isinstance(value, str) for value in ids):
        return False
    operation, session, task, wg, object_id = (str(value) for value in ids)
    org = env.book.org_of_wg(wg)  # a workgroup of the device's verified logs only
    if org is None:
        return False
    async with env.transaction() as conn:
        new = await records.insert(
            conn,
            operation_id=operation,
            session_id=session,
            task_id=task,
            wg_id=wg,
            org_id=org,
            vm_id=VM,
            pending_id=operation,
            op_type="test.run",
            params={},
            requested_at=env.at(),
            idempotency_key=None,
            local_error=None,
            actor_id=None,
        )
        if new:
            await records.update(conn, operation, state="accepted", checked={HANDED_IN: {"object_id": object_id}})
    env.log(f"runner.handover run_{'taken' if new else 'known'} operation_id={operation}")
    return new
