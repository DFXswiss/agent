"""The build loop at the hub (ADR-538 section 4c points 2 and 3, rule E-88; the states: `agent_hub.centralbuilds.loop`).

The hub keeps every state of a build as one row of `hub.central_build` (appended, never changed or deleted, E-66) and
decides each next row in one transaction (`decide`, the job `centralbuilds.loop`, `agent_hub.centralbuilds.jobs`):

1. **Losses** (`_losses`). A running build whose executor is no valid central executor any more
   (`agent_hub.central.store.executors`) or not present (`presence.online_devices`: a live connection with a recent
   heartbeat, the plain presence rule without the minimum runner version, E-89) ends `error` with `executor_lost`; a
   build whose device is not present while it builds or uploads is `lost` and placed again, at most four times per
   build. A running build is never stopped for a feature or a channel its executor no longer announces. Both are read
   once per pass for all builds, as the newest record of every rule's reads (`last_reads`), so a pass stays within the
   maximum at the volume of V18 (`test_loop_timing.py`).
2. **Heads.** For every rule in force the job read the head of the rule's branch with the hub's read-only App
   (ADR-1137); what the read gave is recorded in `hub.central_build_read` when it differs from the newest record (a
   failed read with GitHub's code, message and HTTP status and the App account's quota, a branch that does not exist
   as `not_found`), so the rule is shown with GitHub's error once until it changes (`record_read`). A head becomes a
   build by the rules of `loop.on_head`.
3. **Steps.** A waiting build goes to `judge` with the online valid central executor with the smallest device ID that
   announced `central.builds`, reported its archive channel (`seams.channel`) and - for a branch rule - holds a
   `registry_token` record named by the rule's `registry` and a `github_app` record named by its `app` (the newest
   version of each, sealed to it; metadata only, the hub opens nothing), unless another rule's build of the same image
   runs on the same head. An external rule (amendment of #1632) needs no record: its executor is the first that also
   announces `central.builds.socket` (`SOCKET_FEATURE`, its secrets socket is set up); while none does, the build
   waits and shows the reason `no_socket_executor` once.
4. **Placement.** A build `placing` goes to the platform runner device with the smallest occupancy once it takes the
   build, then the lowest load - while the switch `placement_free_figure` is on and every eligible device has a free
   figure, the highest free figure instead (ADR-2020 D-2020-15, ML-22, `agent_hub.scheduler.core.free_key`) -, then in
   turn (ADR-1452, `agent_hub.scheduler.occupancy`), and to one whose runner is delayed (`core.delayed`) only when no
   other one has room. Eligible is a device that
   the scheduler offers
   the workgroup of the rule's fixed task (`agent_hub.scheduler.load.candidates`: active, online, not closed for new
   work, no central executor, the organization's credit not used up), that announced `ci.central_build`, meets the
   minimum runner version and has room for a VM of the rule's cores: its CPU, its RAM and its disk fit, by what the
   device measured less what the hub promised since (`agent_hub.capacity.single.short`, ADR-2928). A build already
   there counts beside it from its placement until the device measured after its first sample of the build's VM
   (`_sampled`). Without a device the build waits `placing`. A build a device gave back with `refused`
   (`loop.on_refused`, ADR-1774 section 1.4: the device refused its VM before it existed) waits
   `placing` with the reason `refused` and that device in its row,
   and every placement of its head leaves out each device that refused it within the hold (`refusing`, `refusal_hold`:
   `AGENT_HUB_REFUSAL_HOLD_SECONDS`, at least two intervals of the loop): just that VM goes to another
   eligible device, nothing else moves, and while no device can take it, it shows `refused` and is placed as soon as
   one can. The fourth refused placement ends the build `error` with `refused`, and the next poll judges the same head
   again (`loop.judged_again`): that placement ran nothing, and the hold keeps the refusing devices out of the new
   build too.
5. **Retries.** A step the executor reported `unreachable` is ordered again by the next pass, which raises its attempt
   (`loop.retry`) and tells the executor; the report itself orders nothing new, so the step repeats only with the
   hub's poll, and the sixth report ends the build `error` with `unreachable`.

A waiting or placing build of a rule that was removed ends `superseded` with the reason `rule_removed`; a build that
runs at the executor or the device runs on, and the executor refuses an order of a removed rule (`rule_stale`).

**Orders.** The executor reads its running builds in `central.builds` of its desired state (`executor_orders`): the
build, the rule's item of the build's version as the root signed it, the head, the state and the step it orders with
the attempt (the retries so far), and while a device works on it the device and the placement. Next to them it reads
the newest signed item of every rule, removed ones included, in `central.build_rules` (`executor_section`): the
executor verifies them and judges a rule's conflict with the other rules against that set, so a removal or a new
version it was never ordered for still reaches it. The device reads its
builds in `central_builds` (`device_orders`): the build, the executor and its archive channel, the rule's fixed task
with its organization, workgroup and main session (`with_owners`), the kind of the rule (which fixed build command
runs), the cores, the time limit, the size limit, the head and the placement, and `replace_refused` (the hub takes
`refused` with the placement, `REPLACES`) - no repository, branch, path, image or tag.

**The switch.** While the switch `central_builds` is off (`agent_hub.features.CENTRAL_BUILDS`) the job reads no head, so
no head becomes a build, and a pass leaves every waiting build `waiting` (`decide` without `ordering`): nothing new is
ordered. A build that runs already (`loop.RUNNING`) is finished: its losses, retries and placements are decided, its
orders stand in both desired states, its reports count and its image is published, as a newer head never cancels a
running build either. Switched on again, the next pass judges the heads of then and starts the waiting builds.

**Published images** (`published`): the newest `published` row of every external rule with the signed digest and the
revision tag the executor reported (ADR-538 section 4c, amendment of #1632), which `GET /v1/platform/build-rules`
lists for the operator next to the rules (`published`), so a consumer pins exactly that digest.

**Reports** (`step_report`, `device_report`): only from the build's executor (a step) or the build's device; a report
that does not fit the build's state changes nothing - also a `refused` of another placement, so a late, lost and sent
again or repeated refusal never moves a later placement. Every row the hub appends writes the audit row
`central_build.state` with its state and reason (ADR-063: every successful write leaves its own audit row).

**Locks** (E-87, violation V44 of the hub call inventory): the rows of one build are appended one after the other, each
decided from the one before. A report takes the lock of its own build (`lock_build`, from before it reads the build to
its commit) and nothing else of the builds, so it never waits for a pass or for a report of another build. A pass takes
`LOCK` when it is free (one pass at a time; a pass of a second hub process that finds it held writes nothing and never
waits) and first decides every row of points 1 to 3 and 5 without a build's lock, keeping them per rule
(`Changes.put`). At its end it claims and appends them rule by rule (`Changes.commit`): it changes a build it read only
while it gets that build's lock at once and the build is still the row it read (`Changes.claim`, a try that never
waits, then the build's newest `seq` read again under READ COMMITTED); a rule one of whose builds a report holds or
changed meanwhile keeps none of the pass's rows, and the next pass decides it from its newest row. Right before it
claims, a pass that will write a row of a build or place one takes the audit lock and the placement's lock after it
(`agent_hub.scheduler.occupancy.LOCK`, `_audit_lock`), so it waits for the hub's other audited writes while it holds no
build's lock. The placements of point 4 run last (`_place`), and each placed build is claimed the same way. The pass
keeps its audit rows and appends them together last (`agent_hub.audit.chain.held`). So a report of a build the pass
changes waits for the pass only from that build's claim, at the pass's end, to its commit - never for the pass's wait
for the audit lock -, and a writer of the audit chain only from the pass's claims or its audit rows on. A report takes
a build's lock and then the audit lock; the pass takes `LOCK`, then the audit lock, and never waits for a build's lock -
so no two writers wait for each other in a circle. A pass claims a build only where it changes it: a build it leaves as
it is costs no statement.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, hold
from agent_hub.audit.chain import held as audit_kept
from agent_hub.capacity import disk, single
from agent_hub.central import buildrule
from agent_hub.central import store as central
from agent_hub.centralbuilds import loop, seams
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.scheduler import diskroom

Connection = psycopg.Connection[Any]
FEATURE = "central.builds"
"""Announced by a central executor whose archive channel is set up; whether anything is built is the hub's decision
(the switch `central_builds`, `agent_hub.features.CENTRAL_BUILDS`)."""
SOCKET_FEATURE = "central.builds.socket"
"""Announced next to `FEATURE` by an executor whose secrets socket for the external rules is set up
(`agent_runner.central.buildrun.socket_ready`): the one signal by which an external rule gets its executor."""
NO_SOCKET_EXECUTOR = "no_socket_executor"
"""The reason a waiting build of an external rule shows while no serving executor announces `SOCKET_FEATURE`."""
DEVICE_FEATURE = "ci.central_build"
"""Announced by a runner device that carries out the builds of `central_builds`."""
LOAD_UNKNOWN_SCORE = 100
"""The load score a candidate without a stored measurement counts with in the order of the builds (the highest)."""
RULE_REMOVED = "rule_removed"
NO_OWNER = "no_owner"
"""A build of a rule whose fixed task the hub no longer holds or that has no main session (`owners`): nobody would bear
its VM, so it is not placed, or a placed one ends; judged again on a new head or a re-signed rule like every `error`."""
AUDIT = "central_build.state"
READ_AUDIT = "central_build.read"
LOCK = 538_0005
"""The transaction lock of the loop's passes (`lock`): one pass at a time. No report takes it (module docstring,
**Locks**); with a build's ID it keys the lock of that build (`lock_build`), a lock of another key space."""
BUILD_LOCK = "SELECT pg_advisory_xact_lock(%s::int4, hashtext(%s))"
TRY_BUILD_LOCK = "SELECT pg_try_advisory_xact_lock(%s::int4, hashtext(%s))"
SEQ = "SELECT max(seq) FROM hub.central_build WHERE id = %s"
"""The newest `seq` of a build: a pass changes a build only while it is the one the pass read (`Changes.claim`)."""
LOG = logging.getLogger("agent_hub.centralbuilds")
NOT_FOUND = "not_found"
COLUMNS = (
    "id, rule_id, version, label, image, head, state, reason, executor_id, device_id, placements, retries, size,"
    " sha256, digest, tag"
)
NEWEST = (
    f"SELECT b.* FROM unnest(%s::uuid[]) AS r(id) CROSS JOIN LATERAL (SELECT {COLUMNS}, seq, at FROM hub.central_build"
    " WHERE rule_id = r.id ORDER BY n DESC LIMIT 1) AS b"
)
"""The newest row of every rule's builds with its `seq` and its time: one build of a rule does not end before the next
starts, so it is the state of the rule's newest build (`loop.on_head`)."""
BUILD = f"SELECT {COLUMNS} FROM hub.central_build WHERE id = %s ORDER BY seq DESC LIMIT 1"
INSERT = (
    f"INSERT INTO hub.central_build ({COLUMNS}, seq, at)"
    " SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
    " coalesce(max(seq), 0) + 1, %s FROM hub.central_build WHERE id = %s"
)
LAST_READS = (
    "SELECT r.id, l.head, l.failure, l.failure_text, l.status FROM unnest(%s::uuid[]) AS r(id) CROSS JOIN LATERAL"
    " (SELECT head, failure, failure_text, status FROM hub.central_build_read WHERE rule_id = r.id"
    " ORDER BY id DESC LIMIT 1) AS l"
)
"""The newest record of the reads of every rule of a pass in one statement (`last_reads`; the index of
`hub.central_build_read` by rule, newest first)."""
READ_INSERT = (
    "INSERT INTO hub.central_build_read"
    " (rule_id, head, failure, failure_text, status, quota_remaining, quota_limit, quota_reset, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
HOLDS = (
    "SELECT DISTINCT s.kind, s.name FROM hub.central_secret s"
    " JOIN (SELECT id, max(version) AS version FROM hub.central_secret GROUP BY id) n"
    " ON n.id = s.id AND n.version = s.version"
    " WHERE s.device_id = %s"
    " AND ((s.kind = 'registry_token' AND s.name = %s) OR (s.kind = 'github_app' AND s.name = %s))"
)
TASK_WG = "SELECT wg_id FROM hub.task WHERE id = %s"
TASK_OWNERS = (
    "SELECT t.id, t.org_id, t.wg_id, (SELECT s.id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) FROM hub.task t WHERE t.id = ANY(%s::uuid[])"
)
"""The organization, workgroup and newest main session of the fixed tasks of a device's orders (`with_owners`; the
primary key of `hub.task`, the sessions of each task)."""
ANNOUNCED = "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'platform' AND %s = ANY(features)"
CLASSES = "SELECT id, vm_class FROM hub.device WHERE id = ANY(%s::uuid[])"
"""The stored class of the candidates of a placement (`ranked_device`), by the primary key."""
BUILD_CHECK = "build"
"""The name under which a device samples the VM of a central build (`agent_runner.ci.area.BUILD_NAME`)."""
SAMPLED = (
    "SELECT t.device_id::text, s.task_id::text, t.cpus, t.first_seen_at, t.recorded_at FROM hub.test_vm t"
    " JOIN hub.session s ON s.id = t.session_id"
    " JOIN hub.workvm_assignment a ON a.vm_id = t.vm_id AND a.session_id = t.session_id"
    " JOIN hub.metric_latest l ON l.entity_kind = 'workvm' AND l.entity_id = t.vm_id"
    " WHERE t.recorded_at > %s AND t.purpose = 'ci' AND t.device_id = ANY(%s::uuid[]) AND s.task_id = ANY(%s::uuid[])"
    " AND a.role = 'ci' AND a.check_name = %s AND a.head_sha IS NULL"
    " AND l.device_id = t.device_id AND l.session_id = t.session_id AND l.state <> 'deleted'"
    " ORDER BY t.recorded_at, t.vm_id"
)
"""The VMs of central builds the devices sampled and that still exist, recorded since a time (`_sampled`): the test VMs
recorded since then (`test_vm_recorded`), each with one probe of the primary keys of its session, its assignment and its
newest sample. A VM of a repository's own check names its head commit, that of a central build none. The build of a CI
controller had the same name and no head either (`agent_runner.ci.area.Area.build`, ADR-865); no controller orders one
any more (ADR-538 section 4c point 8), so a VM found here is a central build's."""
REFUSAL_ROWS = 64
"""The newest rows of a rule `refusing` reads, so the statement reads a fixed number of rows however long the rule's
history grows. A rule writes at most a few rows per pass of the loop (one placement and its refusal, a step or a retry),
so every refusal within the default hold - and within several minutes of it - is among them. With a much longer hold
an older refusal can fall out of them: that device is then judged by its report again earlier, which costs at most
another refusal of a VM that never ran, never a wrong placement."""
REFUSALS = (
    "SELECT DISTINCT r.rule_id::text, b.device_id::text FROM unnest(%s::uuid[], %s::text[]) AS r(rule_id, head)"
    " CROSS JOIN LATERAL (SELECT head, reason, device_id, at FROM hub.central_build WHERE rule_id = r.rule_id"
    " ORDER BY n DESC LIMIT %s) AS b"
    " WHERE b.head = r.head AND b.reason = 'refused' AND b.device_id IS NOT NULL AND b.at > %s"
)
"""The devices that refused a VM of a rule's head within the hold (`refusing`): the rule's newest `REFUSAL_ROWS` rows
through its index (`central_build_rule`), whatever their state - the refusal that sends a build back to `placing` and
the fourth one, which ends it `error` (`loop.on_refused`), alike."""
REPLACES = "replace_refused"
"""The field of every device order by which the hub says it takes `refused` with the placement (`device_orders`,
`agent_runner.ci.central_build.REPLACES`): a runner reports `refused` only to a hub that sends it."""


@dataclass(frozen=True)
class RuleView:
    """A build rule as the loop reads it from its signed item (`seams.rules`)."""

    item: Mapping[str, Any]

    @property
    def id(self) -> str:
        return str(self.item["id"])

    @property
    def version(self) -> int:
        return int(self.item["version"])

    @property
    def label(self) -> str:
        return str(self.item["label"])

    @property
    def removed(self) -> bool:
        return bool(self.item["removed"])

    def field(self, name: str) -> Any:
        return cast(Mapping[str, Any], self.item["rule"])[name]

    @property
    def external(self) -> bool:
        """An external image rule (`buildrule.kind_of`), whose executor needs no central record."""
        return buildrule.kind_of(cast(Mapping[str, Any], self.item["rule"])) == buildrule.EXTERNAL

    def loop_rule(self) -> loop.Rule:
        return loop.Rule(self.id, self.version, self.label, str(self.field("image")))


@dataclass(frozen=True)
class Read:
    """What the read of a rule's branch gave: its head, or GitHub's code, message and HTTP status, with the App
    account's quota as the read left it (`remaining`, `limit`, `reset` in epoch seconds; ADR-1316 section 4)."""

    head: str | None
    code: str | None = None
    message: str | None = None
    status: int | None = None
    remaining: int | None = None
    limit: int | None = None
    reset: float | None = None


def _build(row: tuple[Any, ...]) -> loop.Build:
    return loop.Build(
        id=str(row[0]),
        rule_id=str(row[1]),
        version=int(row[2]),
        label=str(row[3]),
        image=str(row[4]),
        head=str(row[5]),
        state=str(row[6]),
        reason=row[7],
        executor=None if row[8] is None else str(row[8]),
        device=None if row[9] is None else str(row[9]),
        placements=int(row[10]),
        retries=int(row[11]),
        size=None if row[12] is None else int(row[12]),
        sha256=row[13],
        digest=row[14],
        tag=row[15],
    )


def newest(connection: Connection, rule_ids: Iterable[str]) -> dict[str, loop.Build]:
    """The newest row of each rule's builds, by rule ID (`NEWEST`); no read while there is no rule."""
    return {rule_id: build for rule_id, (build, _seq, _at) in _newest(connection, rule_ids).items()}


def _newest(connection: Connection, rule_ids: Iterable[str]) -> dict[str, tuple[loop.Build, int, datetime]]:
    """`newest` with the `seq` of each row, which a pass checks before it changes the build (`Changes.claim`), and the
    row's time, after which the device must have sampled the VM of a build placed then (`_place`)."""
    wanted = sorted(set(rule_ids))
    if not wanted:
        return {}
    rows = connection.execute(NEWEST, (wanted,)).fetchall()
    return {str(row[1]): (_build(row), int(row[16]), row[17]) for row in rows}


def lock_build(connection: Connection, build_id: str) -> None:
    """The transaction lock of one build (`LOCK` and the build's ID): a report holds it from before it reads the build
    to its commit, so the rows of one build are appended one after the other, each decided from the one before."""
    connection.execute(BUILD_LOCK, (LOCK, build_id))


def build_of(connection: Connection, build_id: str) -> loop.Build | None:
    row = connection.execute(BUILD, (build_id,)).fetchone()
    return None if row is None else _build(row)


def append(connection: Connection, build: loop.Build, now: datetime, reporter: UUID | None = None) -> None:
    """One new row of the build (its next `seq`) and its audit row `central_build.state` (module docstring): of the
    hub for a row the loop decided, of the reporting device for a row its report made."""
    values = (
        build.id,
        build.rule_id,
        build.version,
        build.label,
        build.image,
        build.head,
        build.state,
        build.reason,
        build.executor,
        build.device,
        build.placements,
        build.retries,
        build.size,
        build.sha256,
        build.digest,
        build.tag,
    )
    connection.execute(INSERT, (*values, now, build.id))
    detail: dict[str, str | int | bool | None] = {
        "build_id": build.id,
        "label": build.label,
        "state": build.state,
        "reason": build.reason,
    }
    if build.digest is not None and build.tag is not None:  # the image an external rule published: a consumer pins it
        detail.update({"digest": build.digest, "tag": build.tag})
    kind = "hub" if reporter is None else "device"
    row = AuditRow(at=now, actor_kind=kind, action=AUDIT, result="ok", device_id=reporter, detail=detail)
    hold(connection, row)  # a pass appends its audit rows last (`decide`), a report at once


def views(connection: Connection) -> dict[str, RuleView]:
    """Every rule by ID (`seams.rules`, removed ones included)."""
    return {view.id: view for view in (RuleView(item) for item in seams.rules(connection))}


def to_read(connection: Connection) -> list[RuleView]:
    """The rules in force, whose branch head the job reads."""
    return [view for view in views(connection).values() if not view.removed]


def unfinished(connection: Connection, *, ordering: bool) -> bool:
    """Whether a pass without a head has a build to decide (`jobs.run`): the newest build of a rule, removed ones
    included, runs or - while the hub orders builds (`ordering`) - waits. One read of the rules and one probe of the
    index `central_build_rule` per rule (`NEWEST`), whatever their history holds."""
    states = loop.RUNNING | {loop.WAITING} if ordering else loop.RUNNING
    return any(build.state in states for build in newest(connection, views(connection)).values())


def lock(connection: Connection) -> bool:
    """The transaction lock of the loop's passes (`LOCK`), taken only when free: one pass at a time; no report takes it
    (module docstring, **Locks**). False while another pass holds it."""
    found = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()
    return found is not None and bool(found[0])


def last_reads(connection: Connection, rule_ids: Iterable[str]) -> dict[str, tuple[Any, ...]]:
    """The newest record of each rule's reads, by rule ID, in one statement (`LAST_READS`): a pass compares every
    rule's read with it without a statement per rule."""
    wanted = sorted(set(rule_ids))
    if not wanted:
        return {}
    return {str(row[0]): tuple(row[1:]) for row in connection.execute(LAST_READS, (wanted,)).fetchall()}


def record_read(
    connection: Connection, rule: RuleView, found: Read, now: datetime, last: tuple[Any, ...] | None
) -> bool:
    """Keep what the read gave when it differs from the newest record of the rule (head, code, message and status; the
    quota alone makes no new record), with a log line and the audit row `central_build.read`, so a failed read is shown
    without a query (ADR-1316 section 4): the log line names GitHub's code, status, message and the quota, the audit
    row the same without the message, which stays in the table (an audit detail carries no text of a third party).
    `last` is the rule's newest record, which the pass read for all its rules at once (`last_reads`; None: none)."""
    value = (found.head, found.code, found.message, found.status)
    if last is not None and last == value:
        return False
    reset = None if found.reset is None else datetime.fromtimestamp(found.reset, UTC)
    connection.execute(READ_INSERT, (rule.id, *value, found.remaining, found.limit, reset, now))
    shown = None if reset is None else reset.strftime("%Y-%m-%dT%H:%M:%SZ")
    LOG.info(
        "centralbuilds.read label=%s head=%s failure=%s status=%s remaining=%s limit=%s reset=%s message=%r",
        rule.label,
        found.head,
        found.code,
        found.status,
        found.remaining,
        found.limit,
        shown,
        found.message,
    )
    detail: dict[str, str | int | bool | None] = {
        "label": rule.label,
        "head": found.head,
        "failure": found.code,
        "status": found.status,
        "remaining": found.remaining,
        "limit": found.limit,
        "reset": shown,
    }
    hold(connection, AuditRow(at=now, actor_kind="hub", action=READ_AUDIT, result="ok", detail=detail))
    return True


def serving(connection: Connection, root_key: bytes, now: datetime, online_seconds: int) -> list[UUID]:
    """The executors that serve the builds now, by ID (module docstring, point 1)."""
    valid = central._announced(connection, central.executors(connection, root_key), FEATURE)
    found = central.online(connection, valid, now=now, online_seconds=online_seconds)
    return [executor for executor in found if seams.channel(connection, executor) is not None]


def holds(connection: Connection, executor: UUID, registry: str, app: str) -> bool:
    """The executor holds the newest version of the rule's two records (metadata only)."""
    rows = connection.execute(HOLDS, (executor, registry, app)).fetchall()
    return {row[0] for row in rows} == {"registry_token", "github_app"}


def executor_for(connection: Connection, rule: RuleView, executors: list[UUID]) -> str | None:
    """The executor of a waiting build (module docstring, point 3): for a branch rule the first that holds its two
    records, for an external rule the first that announces `SOCKET_FEATURE` - never by a central record."""
    if rule.external:
        found = next(iter(central._announced(connection, executors, SOCKET_FEATURE)), None)
    else:
        registry, app = str(rule.field("registry")), str(rule.field("app"))
        found = next((executor for executor in sorted(executors) if holds(connection, executor, registry, app)), None)
    return None if found is None else str(found)


def _started(
    connection: Connection, build: loop.Build, rule: RuleView, executors: list[UUID], others: list[loop.Build]
) -> loop.Build | None:
    """The next row of a waiting build: `judge` with its executor (`executor_for`), or, without one, the row that
    shows why an external rule's build waits (`waiting_for_socket`)."""
    executor = executor_for(connection, rule, executors)
    return loop.start(build, executor, others) if executor is not None else waiting_for_socket(build, rule)


def waiting_for_socket(build: loop.Build, rule: RuleView) -> loop.Build | None:
    """The row that shows why a waiting build of an external rule waits: no serving executor announces
    `SOCKET_FEATURE` (`NO_SOCKET_EXECUTOR`); written once, None while it shows it already or for a branch rule."""
    if not rule.external or build.reason == NO_SOCKET_EXECUTOR:
        return None
    return loop.ended(build, loop.WAITING, NO_SOCKET_EXECUTOR)


def device_for(
    connection: Connection,
    rule: RuleView,
    now: datetime,
    online_seconds: int,
    placed: Mapping[str, Sequence[single.Placed]] | None = None,
    *,
    refused: frozenset[str] = frozenset(),
) -> str | None:
    """The device a build is placed on (module docstring, point 4); None while none has room. `rule` is the build's own
    rule version (`_versions_of`): its fixed task's workgroup and its cores. `placed` are the builds each device
    builds, each with its cores and when the device first sampled its VM (`_sampled`): those the device's measurement
    does not hold yet take their CPU, RAM and disk beside the new one (`agent_hub.capacity.single`). `refused` are the
    devices that refused a VM of the build's head within the hold (`refusing`, `refusal_hold`): no candidates, whatever
    their report says."""
    row = connection.execute(TASK_WG, (rule.field("task"),)).fetchone()
    if row is None:
        return None
    return ranked_device(
        connection,
        row[0],
        int(rule.field("cpus")),
        DEVICE_FEATURE,
        now=now,
        online_seconds=online_seconds,
        placed=placed,
        refused=refused,
    )


def admitted(found: list[Any], classes: Mapping[str, str | None]) -> list[Any]:
    """Every candidate with room (`ranked_device` without `admits`, the central builds): nothing more to weigh."""
    return found


def ranked_device(
    connection: Connection,
    wg_id: UUID | str,
    cores: int,
    feature: str,
    *,
    now: datetime,
    online_seconds: int,
    placed: Mapping[str, Sequence[single.Placed]] | None = None,
    refused: frozenset[str] = frozenset(),
    sized: Mapping[str, Sequence[int]] | None = None,
    disks: dict[str, int] | None = None,
    unmeasured: set[str] | None = None,
    admits: Callable[[list[Any], Mapping[str, str | None]], list[Any]] = admitted,
    found: list[Any] | None = None,
    reads: diskroom.Reads | None = None,
) -> str | None:
    """The first of the platform runner devices the scheduler offers the workgroup `wg_id` that announced `feature` and
    has room for a VM of `cores` (module docstring, point 4: the order of ADR-1452, a device whose runner is delayed
    last), or None while none has room; the
    placement of a central build (`device_for`) and of the build of a VM image (ADR-2020 D-2020-8, ML-05,
    `agent_hub.images.store`). `placed` and `refused` as in `device_for`.

    `sized` (the images' placement, which holds the placement lock): the cores of every live build each device holds;
    then the devices are judged as the targets of a placed test run are (`agent_hub.capacity.starts._admit_run`,
    ADR-1776): the workgroup's devices as they are, never by the size of the workgroup's session VM (`run`), and a
    device takes the VM only when its class (`hub.device.vm_class`) offers a VM of `cores`, it reports measured disk
    figures (`diskroom.MEASURED`: a device without them, or with only the legacy room `workvm_disk_room_mib`, which
    `capacity.disk.judge` admits without its reservations, takes none) and holds the disk the VM's
    clone takes in its class by those figures less the hub's reservations not yet in them (`capacity.disk.judge`
    with `diskroom.Reads`, read after the placement lock: the work starts, placed runs and work VMs and the live image
    builds placed since the measurement, `diskroom.IMAGE_RESERVED_SQL` - judged against
    the same disk figures: a device any of whose stored disk figures (`diskroom.STAMPED`) changed between the two
    reads, a heartbeat in between, takes none in this call, `Reserved.measured` in `capacity.disk.judge`), and its
    room is judged by its free CPU (`Candidate.cpu_short`, beside the cores of the live image builds its report does not
    show yet, this pass's own among them) and the class table (`vm_size.memory_mib`, the RAM of each held build and of
    the new one), instead of `placed`. `disks` takes the disk admitted on each device
    that has room, in MiB, which the placement records as its reservation (`hub.vm_image_build.disk_mib`);
    `unmeasured` takes the devices that announced `feature` and would be judged but report no measured disk figure, so
    the placement can say why a build waits. `admits` (the images' placement, `agent_hub.images.store._booking`) keeps
    those of the candidates with room that also hold the VM beside the hub's bookings, given the candidates' classes.

    `found` (the images' placement, `agent_hub.images.store.place_pass`): the workgroup's candidates the caller read
    before it took the placement lock, without their reservations (`load.candidates` with `reserved_now` false, the
    plan). Then the workgroup's candidates are not read again here: the plan's devices are checked against their rows
    now, after the lock (`load.current`, one statement: a device paused, retired, unassigned or disconnected since the
    plan is left out), the rest get their occupancy, round and disk reservations read now (`load.refreshed`, as
    `capacity.room.pick` and
    `capacity.balance.consider` decide on a plan read before their lock), and the classes, the admission (`admits`) and
    the announced feature are read now as without it, so every promise another transaction committed between the plan
    and the lock counts. The reported figures of a candidate are the plan's: while the hub counts the image builds, a
    heartbeat between the plan and the lock that changed a stamped disk figure makes that device take none in this call
    (`Reserved.measured` in `capacity.disk.judge`). Without `found` (the central builds, `device_for`) the candidates
    are read here, after the caller's lock, as before. `reads` (required with `sized`, the images' placement, else a
    ValueError): the disk reservations of the caller's hold of the placement lock, read once per device
    (`diskroom.Reads`)."""
    from agent_hub.scheduler import core, load, occupancy  # noqa: PLC0415 - the scheduler imports the central area

    taken = placed or {}
    classes: dict[str, str | None] = {}
    blocked: set[str] = set()
    run = sized is not None
    if run and reads is None:
        raise ValueError("sized goes only with the reads of the caller's hold of the placement lock")

    def room(candidate: Any) -> bool:
        vm_class = classes.get(candidate.device_id)
        if sized is not None:
            return sized_room(candidate, vm_class, cores, sized.get(candidate.device_id, ()))
        held = single.unmeasured(candidate.capacity.optional, taken.get(candidate.device_id, ()))
        return not single.short(candidate, vm_class, cores, held)

    def sized_room(candidate: Any, vm_class: str | None, cpus: int, held: Sequence[int]) -> bool:
        if vm_class is None or vm_class not in vm_size.CLASSES or vm_size.CLASSES[vm_class].size(cpus) is None:
            return False  # the class offers no VM of this size: the build never runs there
        if not any(key in candidate.capacity.optional for key in disk.MEASURED):
            blocked.add(candidate.device_id)
            return False  # no measured disk figure (none or only the legacy room): no reservation could hold its disk
        need_disk = disk.clone_mib(candidate.capacity, disk.need_mib(cpus, vm_class))
        # its disk less every promise not yet measured holds no clone of this size now, or a heartbeat came between the
        # reads of its figures and of its reservations (`Reserved.measured`: judged by the next pass)
        # the build of an image fills its disk: its whole size, never what an ordinary start is charged
        if disk.judge(candidate.capacity, need_disk, reserved=candidate.reserved, whole=True) != disk.FITS:
            return False
        budget = candidate.capacity.vm_memory_budget_mib
        used = sum(vm_size.memory_mib(held_cpus, vm_class, budget) for held_cpus in held)
        free = budget - candidate.capacity.vm_memory_used_mib - used
        need = vm_size.memory_mib(cpus, vm_class, budget)
        fits = free >= need and not candidate.cpu_short(cpus)
        if fits and disks is not None:
            disks[candidate.device_id] = need_disk
        return fits

    # ADR-1452: the occupancy of now, after the placement lock (the pass holds its own lock `LOCK` first, then this one,
    # in the order every pass takes them, right before its claims, `_audit_lock`; the placements run last, `_place`);
    # a plan read before the lock (`found`) is never read again: its devices are checked once against their rows now
    # (`load.current`: still assigned, active, connected and not closed), then refreshed
    plan = (
        load.candidates(connection, wg_id, now, online_seconds, run=run, reads=reads)
        if found is None
        else load.current(connection, wg_id, found, now, online_seconds, run=run)
    )
    listed = [
        candidate
        for candidate in load.refreshed(connection, plan, reads=reads)
        if candidate.online
        and not candidate.below_minimum
        and not candidate.unpaid
        and not candidate.refused
        and candidate.device_id not in refused
    ]
    if listed:
        rows = connection.execute(CLASSES, ([candidate.device_id for candidate in listed],)).fetchall()
        classes.update({str(row[0]): None if row[1] is None else str(row[1]) for row in rows})
    fitting = admits([candidate for candidate in listed if room(candidate)], classes)
    asked = [candidate.device_id for candidate in fitting] + sorted(blocked)
    announced = {str(device) for (device,) in connection.execute(ANNOUNCED, (asked, feature)).fetchall()}
    if unmeasured is not None:
        unmeasured.update(blocked & announced)
    eligible = [candidate for candidate in fitting if candidate.device_id in announced]
    # a device whose runner is delayed after every other one (`core.delayed`), never left out; then ADR-1452: the
    # smallest occupancy once it takes the build (the builds this pass placed are rows already, so they count),
    # then the lowest load score - or, while every eligible build device has a free figure (only with the switch
    # `placement_free_figure` on), the highest figure (`core.free_key`, ML-22) -, then the turn of the round - never
    # the smallest device ID for good
    by_free = core.free_ordered(eligible)
    weights = occupancy.weights({candidate.device_id: candidate.cores for candidate in eligible})
    round_ = occupancy.round_of(
        (candidate.occupancy for candidate in eligible), (candidate.turn for candidate in eligible)
    )
    ranks = occupancy.turns(candidate.device_id for candidate in eligible)

    def key(candidate: Any) -> tuple[Any, ...]:
        return (
            core.delayed(candidate),
            occupancy.after(candidate.occupancy, weights[candidate.device_id]),
            core.free_key(
                candidate, LOAD_UNKNOWN_SCORE if candidate.load is None else candidate.load.score, by_free=by_free
            ),
            occupancy.turn(ranks, round_, candidate.device_id),
        )

    eligible.sort(key=key)
    return eligible[0].device_id if eligible else None


@dataclass
class Changes:
    """What one pass wrote: the rows, and the executors and devices whose orders changed (they are told `reconcile`).
    `read` is the `seq` of every build the pass read, by build ID; `claimed` the builds whose lock the pass holds;
    `busy` the builds it leaves to its next pass (`claim`). `first` is every rule's newest row as the pass read it, by
    rule ID; `kept` the rows the pass decided per rule and appends at its end (`put`, `commit`); `times` the time of
    the newest row of every build the pass read, by build ID: of a build `building` the time of its placement
    (`_place`)."""

    rows: int = 0
    told: set[str] = field(default_factory=set)
    read: dict[str, int] = field(default_factory=dict)
    claimed: set[str] = field(default_factory=set)
    busy: set[str] = field(default_factory=set)
    first: dict[str, loop.Build] = field(default_factory=dict)
    kept: dict[str, list[loop.Build]] = field(default_factory=dict)
    times: dict[str, datetime] = field(default_factory=dict)

    def claim(self, connection: Connection, build_id: str) -> bool:
        """Whether the pass may change the build: a build it read only while it gets the build's lock at once
        (`TRY_BUILD_LOCK`, never a wait: a report holds it) and the build is still the row it read (`SEQ`, no report
        changed it since); otherwise the build is `busy` for the rest of the pass, and its next pass decides it from
        its newest row. A build the pass created itself is its own."""
        if build_id in self.claimed:
            return True
        if build_id in self.busy:
            return False
        if build_id in self.read:
            locked = connection.execute(TRY_BUILD_LOCK, (LOCK, build_id)).fetchone()
            found = connection.execute(SEQ, (build_id,)).fetchone() if locked is not None and locked[0] else None
            if found is None or found[0] != self.read[build_id]:
                self.busy.add(build_id)
                return False
        self.claimed.add(build_id)
        return True

    def put(self, builds: dict[str, loop.Build], rule_id: str, build: loop.Build) -> None:
        """Keep `build` as the next row of the rule's build, the pass's newest row of that rule: decided now without a
        statement, appended at the pass's end (`commit`) or not at all."""
        self.kept.setdefault(rule_id, []).append(build)
        builds[rule_id] = build

    def commit(self, connection: Connection, builds: dict[str, loop.Build], now: datetime) -> None:
        """Append the kept rows rule by rule, each rule's only while the pass may change every build of its rows
        (`claim`); a rule with a build the pass may not change keeps none of its rows, and its newest row is again the
        one the pass read (module docstring, **Locks**)."""
        for rule_id, rows in sorted(self.kept.items()):
            if all(self.claim(connection, build_id) for build_id in dict.fromkeys(row.id for row in rows)):
                for row in rows:
                    self._append(connection, row, now)
            else:
                builds[rule_id] = self.first[rule_id]  # only a build the pass read can be busy: the rule had one
        self.kept.clear()

    def place(
        self, connection: Connection, builds: dict[str, loop.Build], rule_id: str, build: loop.Build, now: datetime
    ) -> bool:
        """Append a placement at once when the pass may change the build (`claim`): the placements run last
        (`_place`), each one counting the ones before it as rows of the transaction (ADR-1452)."""
        if not self.claim(connection, build.id):
            return False
        self._append(connection, build, now)
        builds[rule_id] = build
        return True

    def _append(self, connection: Connection, build: loop.Build, now: datetime) -> None:
        append(connection, build, now)
        self.rows += 1
        self.told |= {who for who in (build.executor, build.device) if who is not None}


def _losses(
    connection: Connection,
    builds: dict[str, loop.Build],
    root_key: bytes,
    *,
    now: datetime,
    online_seconds: int,
    changes: Changes,
) -> None:
    """A running build whose executor is no valid central executor any more or not present, or whose device is not
    present while it builds or uploads (the plain presence rule: never the minimum runner version, E-89). The valid
    executors and the present devices are read once for every build of the pass (`central.executors`,
    `presence.online_devices`), never per build: a pass at the volume of V18 held the lock of the builds over 100 ms."""
    from agent_hub.stream import presence  # noqa: PLC0415 - the stream area imports the device areas

    running = [build for build in builds.values() if build.running and build.executor is not None]
    placed = [build for build in builds.values() if build.state in loop.ON_DEVICE and build.device is not None]
    valid = {str(found) for found in central.executors(connection, root_key)} if running else set()
    wanted = {str(build.executor) for build in running} | {str(build.device) for build in placed}
    here = {str(found) for found in presence.online_devices(connection, wanted, now, online_seconds)}
    for rule_id, build in sorted(builds.items()):
        changed = None
        executor = build.executor
        if build.running and executor is not None and not (executor in valid and executor in here):
            changed = loop.on_executor_lost(build)
        elif build.state in loop.ON_DEVICE and build.device is not None:
            changed = None if build.device in here else loop.on_device_lost(build)
        if changed is not None:
            changes.put(builds, rule_id, changed)


def decide(
    connection: Connection,
    root_key: bytes,
    heads: Mapping[str, Read],
    now: datetime,
    online_seconds: int,
    *,
    ordering: bool = True,
) -> Changes:
    """One pass of the loop over what the job read (module docstring). Its audit rows are kept and appended together
    last (`agent_hub.audit.chain.held`), so the pass takes the audit lock only at its end (module docstring,
    **Locks**). While another pass runs (a second hub process) it writes nothing and leaves the builds to that pass and
    the job's next one: both decide from the same rows, so it never waits for it. `ordering` false (the switch
    `central_builds` off, whose job reads no head): the pass leaves every waiting build as it is and decides the running
    ones as ever (module docstring, **The switch**)."""
    if not lock(connection):
        LOG.info("centralbuilds.loop pass left to the pass that runs")
        return Changes()
    with audit_kept(connection):
        changes = _pass(connection, root_key, heads, now, online_seconds, ordering=ordering)
    if not changes.rows:
        recorder.unchanged()
    return changes


def _pass(
    connection: Connection,
    root_key: bytes,
    heads: Mapping[str, Read],
    now: datetime,
    online_seconds: int,
    *,
    ordering: bool,
) -> Changes:
    rules = views(connection)
    found_builds = _newest(connection, rules)
    builds = {rule_id: build for rule_id, (build, _seq, _at) in found_builds.items()}
    changes = Changes(
        read={build.id: seq for build, seq, _at in found_builds.values()},
        first=dict(builds),
        times={build.id: at for build, _seq, at in found_builds.values()},
    )
    executors = serving(connection, root_key, now, online_seconds) if ordering else []  # only a waiting build asks
    _losses(connection, builds, root_key, now=now, online_seconds=online_seconds, changes=changes)
    lasts = last_reads(connection, (rule.id for rule in rules.values() if not rule.removed and rule.id in heads))
    for rule in sorted(rules.values(), key=lambda view: view.id):
        found = heads.get(rule.id)
        if rule.removed or found is None:
            continue
        record_read(connection, rule, found, now, lasts.get(rule.id))
        if found.head is None:
            continue
        current = builds.get(rule.id)
        active = current if current is not None and current.state not in loop.ENDED else None
        last = current if current is not None and current.state in loop.ENDED else None
        for row in loop.on_head(rule.loop_rule(), found.head, active, last, str(uuid7())):
            changes.put(builds, rule.id, row)  # a report that holds or changed the active build: the next pass judges
    own = _advance(connection, rules, builds, executors, changes=changes, ordering=ordering)
    for rule_id, build in sorted(builds.items()):
        again = loop.retry(build)
        if again is not None:  # step 5: the step reported `unreachable` is ordered again now, not at the report
            changes.put(builds, rule_id, again)
    _audit_lock(connection, builds, changes)
    changes.commit(connection, builds, now)  # the builds' locks from here to the commit only (module docstring)
    _place(connection, builds, own, now=now, online_seconds=online_seconds, changes=changes)
    return changes


def _audit_lock(connection: Connection, builds: Mapping[str, loop.Build], changes: Changes) -> None:
    """The audit lock and the placement's lock after it (`agent_hub.scheduler.occupancy.lock`), taken before the pass
    claims a build when it will write a row of a build or place one: the pass waits for the hub's other audited writes
    while it holds no build's lock, so a report of a build the pass changes never waits for that wait, only for the
    pass's claims, appends and commit (module docstring, **Locks**; Review 2 at d73d54d5)."""
    from agent_hub.scheduler import occupancy  # noqa: PLC0415 - the scheduler imports the central area

    if changes.kept or any(build.state == loop.PLACING for build in builds.values()):
        occupancy.lock(connection)


def _advance(
    connection: Connection,
    rules: Mapping[str, RuleView],
    builds: dict[str, loop.Build],
    executors: list[UUID],
    *,
    changes: Changes,
    ordering: bool,
) -> dict[str, RuleView | None]:
    """Step 3 of the module docstring and the ends before step 4: a waiting build to its executor, a build of a removed
    rule or of a task without owners ended - kept (`Changes.put`), without a lock. Answers the own rule version of every
    placing and placed build, which the placements at the pass's end use (`_place`). `ordering` false: no waiting build
    is touched (module docstring, **The switch**)."""
    decided = (loop.WAITING, loop.PLACING) if ordering else (loop.PLACING,)
    own = _versions_of(  # the build's own rule version, as its device order names it (`device_orders`), not the newest
        connection,
        rules,
        [
            build
            for _rule_id, build in sorted(builds.items())
            if build.state == loop.PLACING or build.state in loop.ON_DEVICE
        ],
    )
    owned = {rule_id: None if version is None else str(version.field("task")) for rule_id, version in own.items()}
    held = owners(connection, (task for task in owned.values() if task is not None))
    for rule_id, task in sorted(owned.items()):
        build = builds[rule_id]
        if build.state in loop.ON_DEVICE and task not in held:  # its task lost its owners after the placement
            changes.put(builds, rule_id, loop.ended(build, loop.ERROR, NO_OWNER))
    for rule_id, build in sorted(builds.items()):
        view = rules.get(rule_id)
        if build.state not in decided:
            continue
        if view is None or view.removed:
            changes.put(builds, rule_id, loop.ended(build, loop.SUPERSEDED, RULE_REMOVED))
        elif build.state == loop.PLACING:
            if owned[rule_id] not in held:  # nobody would bear its VM: never placed (`with_owners`)
                changes.put(builds, rule_id, loop.ended(build, loop.ERROR, NO_OWNER))
        else:
            # a build the pass read running counts too, as the pass may keep none of its rows (`Changes.commit`)
            others = [other for key, other in (*builds.items(), *changes.first.items()) if key != rule_id]
            started = _started(connection, build, view, executors, others)
            if started is not None:
                changes.put(builds, rule_id, started)
    return own


def _place(
    connection: Connection,
    builds: dict[str, loop.Build],
    own: Mapping[str, RuleView | None],
    *,
    now: datetime,
    online_seconds: int,
    changes: Changes,
) -> None:
    """Step 4 of the module docstring, last in the pass: a placing build to a device with room. The pass took the
    placement's lock, after the audit lock, right before its claims (`_audit_lock`), so it is held only for the
    pass's end (module docstring, **Locks**); each placed build is claimed and appended at once (`Changes.place`). A
    build counts on its device while it builds; one that uploads has no VM any more
    (`agent_runner.ci.area.Area.build_head`)."""
    placing = [build for build in builds.values() if build.state == loop.PLACING and build.id not in changes.busy]
    if not placing:
        return
    working = [
        Working(build.device, str(version.field("task")), int(version.field("cpus")), changes.times[build.id])
        for rule_id, build in builds.items()
        if build.state == loop.BUILDING and build.device is not None and (version := own.get(rule_id)) is not None
    ]
    placed = _sampled(connection, working)
    held = refusing(connection, placing, now)
    for rule_id, build in sorted(builds.items()):
        if build.state != loop.PLACING or build.id in changes.busy:
            continue
        version = own[rule_id]  # a placing build without a held version or owners ended in `_advance`
        assert version is not None
        refused = held.get(rule_id, frozenset())  # ADR-1774 section 1.4: never back to a device that refused it
        device = device_for(connection, version, now, online_seconds, placed, refused=refused)  # its workgroup, cores
        if device is None:
            continue
        started = loop.place(build, device)
        assert started is not None  # the build is placing
        if changes.place(connection, builds, rule_id, started, now):  # a report took the build: no placement
            placed.setdefault(device, []).append((int(version.field("cpus")), None))  # no measurement holds it yet


@dataclass(frozen=True)
class Working:
    """A build a device builds (`_sampled`): the device, the fixed task its VM belongs to, its cores and the time of its
    placement."""

    device: str
    task: str
    cpus: int
    placed_at: datetime


def _sampled(connection: Connection, working: list[Working]) -> dict[str, list[single.Placed]]:
    """The builds `working` by device, each with its cores and when the device first sampled its VM, by the device's
    clock (`SAMPLED`, one statement, none without a build); None while the hub has no such sample. A device reports a
    build `started` before it fetches the head and starts the VM, so only the sample shows that the VM exists.

    A sample names the task, the device and the cores of its VM, not the build. Builds that agree in all three take
    the same room, so each existing VM recorded after a build's placement stands for one of them, the oldest first. A
    VM that ended stands for none. A device whose runner names no purpose or assignment in its samples gives none, and
    its builds count for as long as they build."""
    placed: dict[str, list[single.Placed]] = {}
    if not working:
        return placed
    since = min(build.placed_at for build in working)
    devices, tasks = sorted({build.device for build in working}), sorted({build.task for build in working})
    seen: dict[tuple[str, str, int | None], list[tuple[datetime, datetime]]] = {}
    for device, task, cpus, first, recorded in connection.execute(
        SAMPLED, (since, devices, tasks, BUILD_CHECK)
    ).fetchall():
        seen.setdefault((device, task, cpus), []).append((first, recorded))
    for build in sorted(working, key=lambda item: item.placed_at):
        samples = seen.get((build.device, build.task, build.cpus), [])
        found = next((sample for sample in samples if sample[1] > build.placed_at), None)
        if found is not None:
            samples.remove(found)
        placed.setdefault(build.device, []).append((build.cpus, None if found is None else found[0]))
    return placed


def refusal_hold() -> int:
    """How long a device that refused a VM of a head stays out of that head's placements, in seconds (`refusing`): the
    hub's hold after a refusal for lack of capacity, `AGENT_HUB_REFUSAL_HOLD_SECONDS` (`agent_hub.scheduler.settings`,
    the hold of a refused session's next attempt, bound by the job at every pass), and at least two intervals of the
    loop (`jobs.INTERVAL_SECONDS`). The job sleeps its interval after a pass ends and reads its clock after the heads,
    so two passes lie more than one interval apart: a refusal right after a pass would outlast a hold of one interval
    by less than the next pass's delay (Review 1 at d6b2f1c7). Two intervals always cover the next pass, the one that
    places the VM elsewhere. The hub cannot see why a device refused (its disk, its admission), and a runner's reported
    figures change with nearly every heartbeat, so no report ends the hold earlier."""
    from agent_hub.centralbuilds import jobs  # noqa: PLC0415 - the job imports this module
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the scheduler imports the central area

    return max(settings.refusal_hold_seconds(), 2 * int(jobs.INTERVAL_SECONDS))


def refusing(connection: Connection, placing: list[loop.Build], now: datetime) -> dict[str, frozenset[str]]:
    """The devices each placing build's placement leaves out, by rule ID, in one statement (`REFUSALS`), none without a
    placing build: every device that refused a VM of the build's head within the hold (`refusal_hold`) - of this build
    or of an earlier build of the same head (`loop.judged_again`) - (ADR-1774 section 1.4). So a build goes to an
    eligible device that did not refuse it, and while there is none it waits `placing` and is placed as soon as a device
    can take it: another one, or a refusing one once its hold ended."""
    if not placing:
        return {}
    wanted = sorted({(build.rule_id, build.head) for build in placing})
    since = now - timedelta(seconds=refusal_hold())
    rules, heads = [rule for rule, _ in wanted], [head for _, head in wanted]
    rows = connection.execute(REFUSALS, (rules, heads, REFUSAL_ROWS, since)).fetchall()
    found: dict[str, set[str]] = {}
    for rule_id, device in rows:
        found.setdefault(str(rule_id), set()).add(str(device))
    return {rule_id: frozenset(devices) for rule_id, devices in found.items()}


# -- the orders ------------------------------------------------------------------------------------------------------


def _versions_of(
    connection: Connection, rules: Mapping[str, RuleView], builds: list[loop.Build]
) -> dict[str, RuleView | None]:
    """The build's own rule version of each build, by rule ID (`_items_of`, one read for all of them), the one its
    device order names - its fixed task, workgroup and cores; None when the hub holds no such version (or it is a
    removal)."""
    items = _items_of(connection, rules, builds)
    return {build.rule_id: _version(items.get(build.id)) for build in builds}


def _version(item: Mapping[str, Any] | None) -> RuleView | None:
    return RuleView(item) if item is not None and isinstance(item.get("rule"), Mapping) else None


def _items_of(
    connection: Connection, rules: Mapping[str, RuleView], builds: list[loop.Build]
) -> dict[str, Mapping[str, Any]]:
    """The rule's signed item of each build's version, by build: the newest one when it is that version, else the
    stored version (`seams.items`, one read for every build of a version the rule replaced since); a build whose
    version the hub does not hold is left out."""
    found: dict[str, Mapping[str, Any]] = {}
    older = []
    for build in builds:
        rule = rules.get(build.rule_id)
        if rule is not None and rule.version == build.version:
            found[build.id] = rule.item
        else:
            older.append(build)
    stored = seams.items(connection, [(build.rule_id, build.version) for build in older])
    for build in older:
        if (item := stored.get((build.rule_id, build.version))) is not None:
            found[build.id] = item
    return found


def executor_section(connection: Connection, executor: UUID) -> dict[str, list[dict[str, Any]]]:
    """`central.builds` and `central.build_rules` of the executor's desired state from one read of the rules (module
    docstring, **Orders**)."""
    rules = views(connection)
    return {
        "builds": executor_orders(connection, executor, rules),
        "build_rules": [dict(view.item) for view in sorted(rules.values(), key=lambda view: view.id)],
    }


def executor_orders(
    connection: Connection, executor: UUID, rules: Mapping[str, RuleView] | None = None
) -> list[dict[str, Any]]:
    """`central.builds` of the executor's desired state (module docstring)."""
    rules = views(connection) if rules is None else rules
    mine = [
        build
        for _rule_id, build in sorted(newest(connection, rules).items())
        if build.running and build.executor == str(executor)
    ]
    items = _items_of(connection, rules, mine)
    out = []
    for build in mine:
        if (item := items.get(build.id)) is None:
            continue
        out.append(
            {
                "build_id": build.id,
                "rule": dict(item),
                "head": build.head,
                "state": build.state,
                "step": build.step,
                "attempt": build.retries,
                "device": build.device,
                "placement": build.placements,
                "size": build.size,
                "sha256": build.sha256,
            }
        )
    return out


def device_orders(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """`central_builds` of the device's desired state (module docstring)."""
    rules = views(connection)
    placed = [
        build
        for _rule_id, build in sorted(newest(connection, rules).items())
        if build.state in loop.ON_DEVICE and build.device == str(device) and build.executor is not None
    ]
    items = _items_of(connection, rules, placed)
    channels: dict[str, str | None] = {}
    out = []
    for build in placed:
        if (item := items.get(build.id)) is None:
            continue
        executor = str(build.executor)
        if executor not in channels:  # one read per executor, however many builds it serves
            channels[executor] = seams.channel(connection, UUID(executor))
        rule = cast(Mapping[str, Any], item["rule"])
        out.append(
            {
                "build_id": build.id,
                "executor": executor,
                "channel": channels[executor],
                "task_id": str(rule["task"]),
                # the fixed command the device runs: the root `Dockerfile` of a branch rule, or the recipe's of an
                # external rule (`agent_runner.ci.build.external_command`); never the repository or the recipe's path
                "kind": buildrule.kind_of(rule),
                "cpus": int(rule["cpus"]),
                "timeout_seconds": int(rule["timeout_seconds"]),
                "max_bytes": int(rule["max_bytes"]),
                "head": build.head,
                "placement": build.placements,
                "state": build.state,
                REPLACES: True,  # the hub takes `refused` with this placement (`device_report`, `loop.on_refused`)
            }
        )
    return with_owners(connection, out)


def owners(connection: Connection, tasks: Iterable[str]) -> dict[str, dict[str, str]]:
    """The organization, workgroup and newest main session of each of the fixed tasks `tasks` (`org_id`, `wg_id`,
    `session_id`), read in one statement (`TASK_OWNERS`); a task the hub no longer holds, or that has no main session,
    is left out: nobody would bear a build of it."""
    wanted = sorted(set(tasks))
    if not wanted:
        return {}
    return {
        str(row[0]): {"org_id": str(row[1]), "wg_id": str(row[2]), "session_id": str(row[3])}
        for row in connection.execute(TASK_OWNERS, (wanted,)).fetchall()
        if row[3] is not None
    }


def with_owners(connection: Connection, orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The device's orders with the owners of each rule's fixed task (`owners`): the device checks and ends a build by
    the credit of that organization, and the build's CI VM is billed to that session and its `ci.job` rows written
    under that task, as a build of ADR-865 section 2 belongs to the fixed task and its session (ADR-538 section 4c
    point 3). A build is placed only while its task has owners, and a placed build whose task lost them ends `error`
    with `no_owner` at the loop's next pass (`_advance`), so an order is left out here only in between."""
    found = owners(connection, (str(order["task_id"]) for order in orders))
    return [{**order, **found[order["task_id"]]} for order in orders if order["task_id"] in found]


# -- the published images --------------------------------------------------------------------------------------------

PUBLISHED_ROWS = (
    "SELECT DISTINCT ON (rule_id) rule_id, label, image, head, digest, tag, at FROM hub.central_build"
    " WHERE state = 'published' AND digest IS NOT NULL ORDER BY rule_id, n DESC LIMIT %s"
)
"""The newest published image of every external rule (`published`)."""
PUBLISHED_LIMIT = 500


def published(connection: Connection) -> dict[str, Any]:
    """The newest image every external rule published, by label (module docstring, **Published images**): `{label,
    rule_id, image, head, digest, tag, at}`, the digest the executor signed and read back after the push."""
    rows = connection.execute(PUBLISHED_ROWS, (PUBLISHED_LIMIT,)).fetchall()
    images = [
        {
            "rule_id": str(row[0]),
            "label": str(row[1]),
            "image": str(row[2]),
            "head": str(row[3]),
            "digest": str(row[4]),
            "tag": str(row[5]),
            "at": cast(datetime, row[6]).strftime("%Y-%m-%dT%H:%M:%S.") + f"{row[6].microsecond // 1000:03d}Z",
        }
        for row in rows
    ]
    return {"published": sorted(images, key=lambda image: (image["label"], image["rule_id"]))}


# -- the reports -----------------------------------------------------------------------------------------------------


def _reported(
    connection: Connection, build: loop.Build, now: datetime, changed: loop.Build | None, reporter: UUID
) -> dict[str, Any]:
    if changed is None:
        recorder.unchanged()
        return {"state": build.state}
    append(connection, changed, now, reporter)
    return {"state": changed.state}


def step_report(
    connection: Connection,
    executor: UUID,
    build_id: str,
    *,
    step: str,
    outcome: str,
    reason: str | None,
    now: datetime,
    digest: str | None = None,
    tag: str | None = None,
    seen: list[loop.Build] | None = None,
) -> dict[str, Any]:
    """The executor's report of a step (module docstring); `404 not_found` for a build that is not its own. `digest`
    and `tag` name the image an external rule's build published (`loop.on_step`); `seen` receives the build's newest
    row, so the route names its executor and device without a second read. It takes the build's lock alone
    (`lock_build`), never the lock of the passes (module docstring, **Locks**)."""
    lock_build(connection, build_id)
    build = build_of(connection, build_id)
    if build is None or build.executor != str(executor):
        raise HubError("not_found")
    changed = loop.on_step(
        build,
        step,
        outcome,
        reason,
        digest=digest,
        tag=tag,
        external=outcome == loop.PUBLISHED and _external(connection, build),
    )
    if seen is not None:
        seen.append(build if changed is None else changed)
    return _reported(connection, build, now, changed, executor)


def _external(connection: Connection, build: loop.Build) -> bool:
    """The build's own rule version is an external rule (`_items_of`, as its orders name it): only its `published`
    carries a signed digest and tag (`loop.on_step`); a version the hub does not hold counts as none."""
    version = _version(_items_of(connection, views(connection), [build]).get(build.id))
    return version is not None and version.external


def device_report(
    connection: Connection,
    device: UUID,
    build_id: str,
    body: Mapping[str, Any],
    now: datetime,
    *,
    seen: list[loop.Build] | None = None,
) -> dict[str, Any]:
    """The device's report (module docstring); `404 not_found` for a build not placed on it. `seen` receives the
    build's newest row, so the route names its executor and device without a second read. It takes the build's lock
    alone (`lock_build`), never the lock of the passes (module docstring, **Locks**)."""
    lock_build(connection, build_id)
    build = build_of(connection, build_id)
    if build is None or build.device != str(device):
        raise HubError("not_found")
    changed = loop.on_device(
        build,
        str(device),
        str(body["outcome"]),
        reason=body.get("reason"),
        size=body.get("size"),
        sha256=body.get("sha256"),
        placement=body.get("placement"),
    )
    if seen is not None:
        seen.append(build if changed is None else changed)
    return _reported(connection, build, now, changed, device)
