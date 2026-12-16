"""The section `central` of `GET /v1/device/state` (rule E-62, ADR-538 section 7 steps P1 and P2; 03-api.md section
6.1).

`{"api": 2, "functions", "executor", "certificates", "operations", "routed", "renewals", "minted", "platform_head"}`,
sent to every active device (`api` 2 since step P2: the function `measurement` and the fields `renewals` and
`platform_head`; step P4 adds the function `revocation` and the field `minted`, which an older runner ignores):

- `functions` - the flag of the desired state: the functions that run centrally now (`agent_hub.central.store`:
  `requests`, `operations`, `pull_outcomes`, `measurement`, each while a valid central executor announced its
  feature), sorted. A runner of step P2 acts on `measurement` (a runner device then hands its pending renewals to the
  central executors, `agent_runner.central.renewals`); the other functions it only reads, and a runner of a later step
  stops doing what they name (ADR-538 steps P3 and P4). Empty for
  a device of an organization (the recorded exception of ADR-538 section 6 until D-538-1) and while no valid central
  executor announced anything, so nothing changes for a running device without a central executor. The flag is the
  same for every platform device and says only that a function runs centrally; what goes where is decided per item -
  an operation by the `executor_id` of its registration, a device request by the hub's `preferred` device;
- `executor` - the device itself is named in a valid central certificate;
- `certificates` - the valid central certificates (by device), so a verifier checks the root signature itself and
  never trusts the hub's word; empty for a device of an organization;
- `operations` - for a central executor: the accepted operations routed to it (`accepted` or `executing`), oldest
  decision first, at most `PAGE`; it reads each `operation.params` event, executes the operation with the acting
  person's credential and reports the result event and the steps in its own outbox (`operation_transition`);
- `routed` - for the device of the sessions: its operations routed to a central executor that are open or ended within
  the last `ROUTED_WINDOW`, with their state and result event, at most `PAGE`: the open ones first, each group oldest
  decision first, so the bound cuts only ended operations while fewer than `PAGE` are open;
- `renewals` - for a central executor: the pending renewals runner devices handed to it, sealed to its valid
  certification, that nobody confirmed (`agent_hub.central.renewals.listed`, ADR-538 section 6, step P2), oldest
  first: it opens each with its device key,
  writes the renewed record and confirms the hand-over;
- `minted` - for a central executor: the hashes of minted GitHub tokens runner devices handed to it, sealed to its
  valid certification, that it did not confirm (`agent_hub.central.minted.listed`, ADR-538 section 6, step P4), oldest
  first: it opens each with its device key, keeps the hash and confirms its copy, and revokes the token at GitHub on a
  disconnect;
- `platform_head` - for a central executor: the `seq` of the hub's stored platform-log head (absent while the hub
  stores none). An executor whose verified copy is behind it waits with a hand-over whose sender its copy shows
  decertified or whose signature fails, instead of refusing it (the sender may be certified again, ADR-471); it
  refuses only at this head (`agent_runner.central.renewals.behind`);
- `relay` - for a central executor that announced `central.relay`: the sessions whose grants it issues and serves
  (`agent_hub.central.relay.listed`, ADR-538 section 3a); absent for every other device;
- `builds` - for a central executor that announced `central.builds`: its running image builds with the step each
  orders (`agent_hub.centralbuilds.store.executor_orders`, ADR-538 section 4c point 2); absent for every other device.

The field `central_builds` (ADR-538 section 4c point 3): for a platform device that announced `ci.central_build`, the
builds placed on it that it builds or uploads (`agent_hub.centralbuilds.store.device_orders`); absent for every other
device. The device's kind and features come from one read (`DEVICE`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from agent_hub.central import minted, relay, renewals, store
from agent_hub.centralbuilds import store as builds
from agent_hub.crypto.encoding import format_time
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.platform import log as platform_log

API = 2
PAGE = 500
ROUTED_WINDOW = timedelta(hours=1)
OPEN = ["accepted", "executing"]


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _operations(request: StateRequest) -> list[dict[str, Any]]:
    rows = request.connection.execute(
        "SELECT id, org_id, wg_id, task_id, session_id, device_id, type, state, params_event_id, github_identity,"
        " triggered_by, decided_at FROM hub.operation WHERE executor_id = %s AND state = ANY(%s)"
        " ORDER BY decided_at, id LIMIT %s",
        (request.device_id, OPEN, PAGE),
    ).fetchall()
    names = (
        "operation_id",
        "org_id",
        "wg_id",
        "task_id",
        "session_id",
        "device_id",
        "type",
        "state",
        "params_event_id",
        "github_identity",
        "triggered_by",
    )
    return [
        {
            **{name: _text(value) for name, value in zip(names, row[:-1], strict=True)},
            "decided_at": format_time(row[-1]),
        }
        for row in rows
    ]


def _routed(request: StateRequest) -> list[dict[str, Any]]:
    rows = request.connection.execute(
        "SELECT id, executor_id, state, error_code, result_event_id FROM hub.operation"
        " WHERE device_id = %s AND executor_id IS NOT NULL AND (state = ANY(%s) OR finished_at > %s)"
        " ORDER BY (state = ANY(%s)) DESC, decided_at, id LIMIT %s",
        (request.device_id, OPEN, request.now - ROUTED_WINDOW, OPEN, PAGE),
    ).fetchall()
    return [
        {
            "operation_id": str(row[0]),
            "executor_id": str(row[1]),
            "state": str(row[2]),
            "error_code": row[3],
            "result_event_id": _text(row[4]),
        }
        for row in rows
    ]


DEVICE = "SELECT kind, features FROM hub.device WHERE id = %s"
"""The device's kind and announced features in one read: the platform check and the features of the image builds
(`central.builds`, `ci.central_build`) take no read of their own (ADR-1191: the device state is violation V1)."""


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The fields `central` and `central_builds` for the device of `request` (module docstring)."""
    root = request.config.platform_root_key
    row = request.connection.execute(DEVICE, (request.device_id,)).fetchone()
    platform = row is not None and row[0] == "platform"
    features = frozenset(row[1] or ()) if row is not None else frozenset()
    executor = platform and store.is_executor(request.connection, request.device_id, root)
    head = platform_log.stored_head(request.connection) if executor else None
    window = request.config.device_online_seconds
    online = relay.Online(request.now, window)
    section: dict[str, Any] = {
        "api": API,
        "functions": store.functions(
            request.connection, request.device_id, root, now=request.now, online_seconds=window
        ),
        "executor": executor,
        "certificates": store.valid_certificates(request.connection, root) if platform else [],
        "operations": _operations(request) if executor else [],
        "routed": _routed(request) if platform else [],
        "renewals": renewals.listed(request.connection, request.device_id, root) if executor else [],
        "minted": minted.listed(request.connection, request.device_id, root) if executor else [],
        **({} if head is None else {"platform_head": head.seq}),
    }
    if executor and relay.serves(request.connection, request.device_id, root, online):
        section["relay"] = {"sessions": relay.listed(request.connection, request.device_id, root, online)}
    if executor and builds.FEATURE in features:
        section["builds"] = builds.executor_orders(request.connection, request.device_id)
    placed = platform and builds.DEVICE_FEATURE in features
    return {
        "central": section,
        "central_builds": builds.device_orders(request.connection, request.device_id) if placed else OMIT,
    }


SECTION = Section(fields=("central", "central_builds"), provide=provide)
