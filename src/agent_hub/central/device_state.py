"""The section `central` of `GET /v1/device/state` (rule E-62, ADR-538 section 7 steps P1, P2 and P4; 03-api.md
section 6.1).

`{"api": 4, "functions", "executor", "certificates", "operations", "routed", "renewals", "minted", "platform_head",
"checks", "redeliveries", "transfers"}`, sent to every active device (`api` 2 since step P2: the function `measurement`
and the fields `renewals` and `platform_head`; step P4 adds the function `revocation` and the field `minted`; `api` 3,
with `limits.api` 6, the fields of the operation protocol of ADR-538 section 4b below - an older runner ignores every
field it does not know, so it keeps the behaviour of `api` 2; `api` 4: the hub tells the generations of a handed-over
renewal apart, so a runner names them in its hand-overs, which an older hub would refuse):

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
  person's credential and reports the result event and the steps in its own outbox (`operation_transition`). Since
  `api` 3 every entry names `handover` (the registration named the hand-over of ADR-538 section 4b point 1),
  `boot_key` and `boot_sig` (the session's boot key the executor seals the result to and the session device's
  `handover-boot` signature over it, which the executor verifies, 04-crypto.md section 4.15f; null without hand-over);
- `routed` - for the device of the sessions: its operations routed to a central executor that are open or ended within
  the last `ROUTED_WINDOW`, with their state and result event, at most `PAGE`: the open ones first, each group oldest
  decision first, so the bound cuts only ended operations while fewer than `PAGE` are open; of more than `PAGE` ended
  ones the list takes those that ended first;
- `renewals` - for a central executor: the pending renewals runner devices handed to it, sealed to its valid
  certification, that nobody confirmed (`agent_hub.central.renewals.listed`, ADR-538 section 6, step P2), oldest
  first: it opens each with its device key,
  writes the renewed record and confirms the hand-over. An entry names the generation of its renewal and the sender's
  signature over it (`generation`, `generation_sig`), unless the sender runs an older release;
- `minted` - for a central executor: the hashes of minted GitHub tokens runner devices handed to it, sealed to its
  valid certification, that it did not confirm (`agent_hub.central.minted.listed`, ADR-538 section 6, step P4), oldest
  first: it opens each with its device key, keeps the hash and confirms its copy, and revokes the token at GitHub on a
  disconnect;
- `platform_head` - for a central executor: the `seq` of the hub's stored platform-log head (absent while the hub
  stores none). An executor whose verified copy is behind it waits with a hand-over whose sender its copy shows
  decertified or whose signature fails, instead of refusing it (the sender may be certified again, ADR-471); it
  refuses only at this head (`agent_runner.central.renewals.behind`);
- `relay` - for a central executor that announced `central.relay`: the sessions whose grants it issues and serves
  (`agent_hub.central.relay.listed`, ADR-538 section 3a) and the placed test runs that asked for model access
  (`agent_hub.central.runs.listed`, ADR-2970); absent for every other device;
- `builds` - for a central executor that announced `central.builds`: its running image builds with the step each
  orders (`agent_hub.centralbuilds.store.executor_orders`, ADR-538 section 4c point 2); absent for every other device.

The field `central_builds` (ADR-538 section 4c point 3): for a platform device that announced `ci.central_build`, the
builds placed on it that it builds or uploads (`agent_hub.centralbuilds.store.device_orders`); absent for every other
device. The device's kind and features come from the row the device state keeps (`agent_hub.device.row`), also for
`transfers` below.

The fields of the operation protocol (`api` 3; `agent_hub.central.transfers` keeps the record `hub.central_transfer`
they are read from), each a list of at most `PAGE` entries, oldest first:

- `checks` - for a central executor: the open pre-check requests the hub named it for (`CHECKS`): the newest request
  of an operation whose newest route still names this executor and the requesting device, that no answer of it
  followed and that came within `transfer.KEEP` (the relay holds its items no longer);
- `redeliveries` - for a central executor: the requests for re-delivery of the results of operations routed to it
  (`REDELIVERIES`): the newest request of an operation that neither a result nor `result_gone` followed, within
  `transfers.GONE_AFTER` (after it the hub answers the device `gone` by itself), with the requesting device, the boot
  key and its signature, which the executor verifies against exactly that device's key;
- `transfers` - for the device of a session, a platform device that announced `central.handover` (only such a device
  hands an operation over): the values that came for it and it has not taken (`TRANSFERS`) - a pre-check answer of the
  newest pre-check request, while the session runs on this device; a git metadata answer, a result or `result_gone`
  that no request for re-delivery followed - within `transfer.KEEP`, each with its executor and that executor's archive
  channel as it reported it last (`channel`, `agent_hub.central.channel`, null while it reported none).

`checks` and `redeliveries` are absent for every device but a central executor, `transfers` for every device that did
not announce `central.handover`. The outcomes and obligations of merged pull requests and the conflicts of open ones are
no fields of this section: they are the hub's own by rule E-88 (ADR-1316 P8 and P9). Nothing of the branch keeper is
left to the executor (ADR-538 section 4b point 7): ADR-1316 D-4 decided that the platform writes no merge commit on a
task's branch, and the keeper left the runner with P9a.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from agent_hub.central import build_rules, minted, relay, renewals, runs, store
from agent_hub.central.transfer import KEEP
from agent_hub.central.transfers import GONE_AFTER
from agent_hub.centralbuilds import store as builds
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.db import kept
from agent_hub.device import row as device_row
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.orgs.logs import platform_head

API = 4
PAGE = 500
ROUTED_WINDOW = timedelta(hours=1)
OPEN = ["accepted", "executing"]
"""The states of an open operation. `OPERATIONS` and `ROUTED` name them as constants, never as a parameter: the route
plans each statement once for all values (`agent_hub.device.routes.STATE_SNAPSHOT`), and such a plan uses a partial
index only when the statement itself proves the index's condition."""
OPERATIONS = (
    "SELECT id, org_id, wg_id, task_id, session_id, device_id, type, state, params_event_id, github_identity,"
    " triggered_by, boot_key, boot_sig, decided_at FROM hub.operation"
    " WHERE executor_id = %s AND state IN ('accepted', 'executing') ORDER BY decided_at, id LIMIT %s"
)
"""The open operations routed to an executor (module docstring; index `operation_executor_open`)."""
CHECKS = (
    "SELECT t.operation_id, t.session_id, t.device_id, r.type, t.at FROM hub.central_transfer t"
    " JOIN LATERAL (SELECT n.device_id, n.type, n.executor_id FROM hub.central_route n"
    " WHERE n.operation_id = t.operation_id ORDER BY n.id DESC LIMIT 1) r ON true"
    " WHERE t.executor_id = %s AND t.step = 'came' AND t.kind = 'params' AND t.at > %s"
    " AND r.executor_id = t.executor_id AND r.device_id = t.device_id"
    " AND NOT EXISTS (SELECT 1 FROM hub.central_transfer a WHERE a.operation_id = t.operation_id AND a.id > t.id"
    " AND a.step = 'came' AND a.kind IN ('params', 'check'))"
    " ORDER BY t.at, t.id LIMIT %s"
)
"""The open pre-check requests of an executor (module docstring; index `central_transfer_check`)."""
REDELIVERIES = (
    "SELECT t.operation_id, t.session_id, t.device_id, t.boot_key, t.boot_sig, t.at FROM hub.central_transfer t"
    " WHERE t.executor_id = %s AND t.step = 'redeliver' AND t.at > %s"
    " AND NOT EXISTS (SELECT 1 FROM hub.central_transfer a WHERE a.operation_id = t.operation_id AND a.id > t.id"
    " AND (a.step = 'redeliver' OR (a.step = 'came' AND a.kind IN ('result', 'result_gone'))))"
    " ORDER BY t.at, t.id LIMIT %s"
)
"""The open requests for re-delivery of an executor (module docstring; index `central_transfer_redeliver`)."""
TRANSFERS = (
    "SELECT o.operation_id, o.kind, o.executor_id, c.url, o.at FROM ("
    "SELECT t.id, t.operation_id, t.kind, t.executor_id, t.at FROM hub.central_transfer t"
    " LEFT JOIN LATERAL (SELECT a.id FROM hub.central_transfer a WHERE a.operation_id = t.operation_id"
    " AND a.id > t.id AND ((a.step IN ('came', 'taken') AND a.kind = t.kind)"
    " OR (t.kind = 'check' AND a.step = 'came' AND a.kind = 'params')"
    " OR (t.kind <> 'check' AND a.step = 'redeliver')) ORDER BY a.id LIMIT 1) z ON true"
    " WHERE t.device_id = %s AND t.step = 'came' AND t.kind <> 'params' AND t.at > %s AND z.id IS NULL"
    " AND (t.kind <> 'check' OR EXISTS (SELECT 1 FROM hub.session s WHERE s.id = t.session_id"
    " AND s.device_id = t.device_id))"
    " ORDER BY t.at, t.id LIMIT %s) o"
    " LEFT JOIN LATERAL (SELECT h.url FROM hub.central_channel h WHERE h.executor_id = o.executor_id"
    " ORDER BY h.id DESC LIMIT 1) c ON true"
    " ORDER BY o.at, o.id"
)
"""The values that came for a session's device and it has not taken (module docstring). Bounded on its own, however
many values are open (E-87, ADR-1191): the rows are walked in order on the index `central_transfer_device` and the walk
stops at the page; whether a later record closes a row is one probe of the index `central_transfer_operation`
(`operation_id`, `id`) per row, a lateral subquery with `LIMIT 1` that the planner can neither pull up nor turn into a
hash anti join over the whole table (it does so with a `NOT EXISTS`, whose limit it drops); and the channel address is
joined only to the rows of the page."""


ROUTED = (
    "SELECT r.id, r.executor_id, r.state, r.error_code, r.result_event_id FROM ("
    "(SELECT id, executor_id, state, error_code, result_event_id, decided_at, true AS open FROM hub.operation"
    " WHERE device_id = %s AND executor_id IS NOT NULL AND state IN ('accepted', 'executing')"
    " ORDER BY decided_at, id LIMIT %s)"
    " UNION ALL"
    " (SELECT id, executor_id, state, error_code, result_event_id, decided_at, false AS open FROM hub.operation"
    " WHERE device_id = %s AND executor_id IS NOT NULL AND finished_at > %s AND finished_at < %s"
    " AND state NOT IN ('accepted', 'executing') ORDER BY finished_at, id LIMIT %s)) r"
    " ORDER BY r.open DESC, r.decided_at, r.id LIMIT %s"
)
"""A device's operations routed to a central executor that are open or finished within `ROUTED_WINDOW` (module
docstring), at most `PAGE`: the open ones first, each group oldest first. Each half walks its own index
(migration `20261216141431_operation_routed_window_indexes`) in its order and stops at the page, however many
operations the window holds (ADR-1191): the open ones on `operation_routed_open` by their decision, the finished ones
on `operation_routed_finished` by their end. The finished half is cut by its end and not by its decision on purpose:
ordered by the decision, the generic plan a prepared statement keeps after its first runs walks `operation_routed`
through every routed operation of the device. Its window is a range with an upper bound one window after the hub's
time, which excludes nothing the hub wrote (with a lower bound alone, a generic plan takes a third of the table for it
and reads it whole). The states are those of `OPEN`."""


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _b64u(value: bytes | None) -> str | None:
    return None if value is None else b64u_encode(bytes(value))


def _operations(request: StateRequest) -> list[dict[str, Any]]:
    """`operations` of a central executor (module docstring)."""
    rows = request.connection.execute(OPERATIONS, (request.device_id, PAGE)).fetchall()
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
            **{name: _text(value) for name, value in zip(names, row[:11], strict=True)},
            "handover": row[11] is not None,
            "boot_key": _b64u(row[11]),
            "boot_sig": _b64u(row[12]),
            "decided_at": format_time(row[13]),
        }
        for row in rows
    ]


def _checks(request: StateRequest) -> list[dict[str, Any]]:
    """`checks` of a central executor (module docstring)."""
    rows = request.connection.execute(CHECKS, (request.device_id, request.now - KEEP, PAGE)).fetchall()
    return [
        {
            "operation_id": str(row[0]),
            "session_id": str(row[1]),
            "device_id": str(row[2]),
            "type": str(row[3]),
            "at": format_time(row[4]),
        }
        for row in rows
    ]


def _redeliveries(request: StateRequest) -> list[dict[str, Any]]:
    """`redeliveries` of a central executor (module docstring)."""
    rows = request.connection.execute(REDELIVERIES, (request.device_id, request.now - GONE_AFTER, PAGE)).fetchall()
    return [
        {
            "operation_id": str(row[0]),
            "session_id": str(row[1]),
            "device_id": str(row[2]),
            "boot_key": _b64u(row[3]),
            "boot_sig": _b64u(row[4]),
            "at": format_time(row[5]),
        }
        for row in rows
    ]


def _transfers_read(request: StateRequest) -> kept.Read:
    return kept.Read(TRANSFERS, (request.device_id, request.now - KEEP, PAGE))


def _transfers(request: StateRequest) -> list[dict[str, Any]]:
    """`transfers` of a session's device (module docstring)."""
    rows = kept.rows(request.connection, _transfers_read(request))
    return [
        {
            "operation_id": str(row[0]),
            "kind": str(row[1]),
            "executor_id": str(row[2]),
            "channel": _text(row[3]),
            "at": format_time(row[4]),
        }
        for row in rows
    ]


def _routed_read(request: StateRequest) -> kept.Read:
    since, until = request.now - ROUTED_WINDOW, request.now + ROUTED_WINDOW
    return kept.Read(ROUTED, (request.device_id, PAGE, request.device_id, since, until, PAGE, PAGE))


def _routed(request: StateRequest) -> list[dict[str, Any]]:
    rows = kept.rows(request.connection, _routed_read(request))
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


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The fields `central` and `central_builds` for the device of `request` (module docstring). The device's kind and
    announced features come from the row the device state keeps (`agent_hub.device.row`): the platform check
    and the features of the image builds (`central.builds`, `ci.central_build`) take no read of their own (ADR-1191:
    the device state is violation V1)."""
    root = request.config.platform_root_key
    row = device_row.of(request.connection, request.device_id)  # kept for the request (`agent_hub.device.row`)
    platform = row is not None and row.kind == "platform"
    features = row.features if row is not None else frozenset()
    # the executors and the platform log's head are read once for every section (`agent_hub.db.kept`)
    executor = platform and request.device_id in store.executor_facts(request.connection, root)
    head = platform_head(request.connection) if executor else None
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
        "renewals": (
            renewals.listed(request.connection, request.device_id, root, named=request.named) if executor else []
        ),
        "minted": minted.listed(request.connection, request.device_id, root) if executor else [],
        **({} if head is None else {"platform_head": head[0]}),
    }
    if executor and relay.serves(request.connection, request.device_id, root, online):
        section["relay"] = {
            "sessions": relay.listed(request.connection, request.device_id, root, online),
            "runs": runs.listed(request.connection, request.device_id, request.now),
        }
    if executor:
        section["checks"] = _checks(request)
        section["redeliveries"] = _redeliveries(request)
    if platform and store.HANDOVER in features:
        section["transfers"] = _transfers(request)
    if executor and builds.FEATURE in features:
        section.update(builds.executor_section(request.connection, request.device_id))
    placed = platform and builds.DEVICE_FEATURE in features
    return {
        "central": section,
        "central_builds": builds.device_orders(request.connection, request.device_id) if placed else OMIT,
    }


def lists(request: StateRequest) -> tuple[kept.Read, ...]:
    """The reads of `routed` and `transfers` and of the build rules behind `central_builds` for a platform device, also
    for one that did not announce `central.handover` and gets no `transfers`: the lists follow the kind alone
    (`Section.lists`)."""
    row = request.device()
    if row is None or row.kind != "platform":
        return ()
    return (_routed_read(request), _transfers_read(request), build_rules.NEWEST_READ)


SECTION = Section(
    fields=("central", "central_builds"), provide=provide, lists=lists, ahead=lambda _request: (store.FACTS_READ,)
)
