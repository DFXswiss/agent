"""The merge constraints the hub keeps of every workgroup and applies to its own merges (ADR-1316 D-7, ADR-1660
section 5 as amended on 2026-12-19).

A workgroup's merge constraints - its merge criteria (`passed_verdicts`, `verdict_profile`, `checks_green`,
`github_approvals`), `separate_duties` and `protected_branches` - live in its `settings.workgroup` events, sealed with
the workgroup key, which the hub never holds. The hub keeps a copy in the clear (`hub.wg_merge_constraints`):

- **Publish** (`publish`): a holder of the workgroup key publishes the constraints of the settings it read, with the
  `scope_seq` and the ID of the settings event they mirror - a person with `wg:write`, never a session
  (`PUT /v1/workgroups/{wg}/merge-constraints`, the web client and `agent-platform wg settings` after every save), or a
  device assigned to the workgroup (`PUT /v1/device/workgroups/{wg}/merge-constraints`, the runner's background step,
  which migrates every existing workgroup without a person). A workgroup without any settings event publishes
  `scope_seq` 0 without an event: the defaults. The hub accepts a publication only when it names exactly the newest
  `settings.workgroup` event of the workgroup scope the hub holds (`newest`), else `409 conflict` with the reason
  `settings_stale`; the same event again with the same constraints changes nothing, with other constraints it is
  `409 conflict` `constraints_mismatch` (the first publication of an event stands, and the next save of the settings
  publishes anew). Every accepted change is audited (`AUDIT`) and its old values stay in `hub.row_history`.
- **Read** (`read`, `GET /v1/workgroups/{wg}/merge-constraints`, `wg:read`): the kept constraints, the newest settings
  event's `scope_seq` and whether they mirror it (`current`).
- **Check** (`KeptCriteria`): the seam of the merge assessment (`agent_hub.mergepolicy.engine.HubAssessor`, the
  argument `criteria`): for a merge request, None when every kept constraint of its workgroup holds for exactly its
  pinned head, else the reason. It never treats a missing fact as met and applies each constraint at least as strictly
  as the device's `agent_runner.reviews.criteria.refusal` and `github.merge`'s check of the protected branches:
  - `merge_criteria`: no constraints are kept for the workgroup, or they mirror an older settings event than the newest
    the hub holds;
  - `branch_protected`: the base matches a protected-branch pattern (`*` any characters but `/`, the device's
    `operations.rules.protected`), compared as written and without case - a protected base is never merged by the hub;
  - `merge_verdicts_unread`: the criteria ask for passed verdicts, which only the devices of the workgroup read (the
    parameters and results of `review.verdict` are sealed for the hub, and the hub keeps no verdict of its own), so
    the hub never counts one as met;
  - `facts_unread`: checks or approvals are asked for and the hub's kept facts of the pull request
    (`hub.core_pull_facts`) are not fresh for exactly the pinned head (`agent_hub.automerge.hubfacts.fresh`), or its
    checks did not read in the build;
  - `checks_not_green`: `checks_green` and the state of every check run and status of exactly the head
    (`hub.core_check`, `rules.checks.checks_state`, the hub's own status left out as the device leaves it out) is not
    `success` - also `none`, a head without any check;
  - `approvals_missing`: fewer approving GitHub reviews of exactly the head than `github_approvals`; the hub counts
    only approvers who may write the repository and no App (`hubfacts._approvals`), so never more than the device.
  `separate_duties` asks that no session that made, pushed or rebased a commit merges or gives a counted verdict: the
  hub merges itself with its own merge App (ADR-1316 D-1) and no session ever merges (ADR-1433), and with passed
  verdicts asked for it counts none at all, so the rule holds for every merge the hub makes.

Every statement reads by a key or an index (`hub.event` through `event_wg_settings`, migration
`20261219082645_event_wg_settings`) and holds 100 ms (ADR-1191, hub-call inventory M58).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.merging.policy import Pinned
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
KIND = "settings.workgroup"
AUDIT = "workgroup.merge_constraints"
READ_AUDIT = "read.workgroup.merge_constraints"
MAX_PATTERNS = 100
"""At most this many protected-branch patterns, as the settings contract allows (`wgsettings.MAX_PATTERNS`)."""
STALE = "settings_stale"
MISMATCH = "constraints_mismatch"
CRITERIA = "merge_criteria"
PROTECTED = "branch_protected"
VERDICTS = "merge_verdicts_unread"
UNREAD = "facts_unread"
NOT_GREEN = "checks_not_green"
APPROVALS = "approvals_missing"
REASONS = (CRITERIA, PROTECTED, VERDICTS, UNREAD, NOT_GREEN, APPROVALS)
"""Every reason of the check (module docstring), in the order it is checked."""
HEADS = "refs/heads/"

COLUMNS = (
    "wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile, checks_green, github_approvals,"
    " separate_duties, protected_branches, published_kind, published_by, published_at"
)
NEWEST = (
    "SELECT scope_seq, id FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'"
    " ORDER BY scope_seq DESC LIMIT 1"
)
"""The newest settings event of a workgroup scope the hub holds (index `event_wg_settings`)."""
_READ = (
    f"SELECT {COLUMNS}, (SELECT e.scope_seq FROM hub.event e WHERE e.scope_id = %(wg)s"
    " AND e.kind = 'settings.workgroup' ORDER BY e.scope_seq DESC LIMIT 1)"
    " FROM (SELECT 1) one LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = %(wg)s"
)
"""The kept constraints of a workgroup (none: a row of nulls) with the newest settings event's `scope_seq`."""
KEPT = (
    "SELECT m.base, c.scope_seq, c.passed_verdicts, c.checks_green, c.github_approvals, c.protected_branches,"
    " (SELECT e.scope_seq FROM hub.event e WHERE e.scope_id = m.wg_id AND e.kind = 'settings.workgroup'"
    " ORDER BY e.scope_seq DESC LIMIT 1)"
    " FROM hub.merge_request m LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = m.wg_id WHERE m.id = %s"
)
"""A merge request's base, the kept constraints of its workgroup and the newest settings event of the workgroup."""
FACTS = (
    "SELECT p.head_sha, f.head_sha, f.facts, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(k.kind, k.name, k.status, k.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check k WHERE k.repo_id = r.id AND k.head_sha = p.head_sha AND k.kind IN ('check_run', 'status'))"
    " FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE m.id = %s"
)
"""The hub's kept facts of a merge request's pull request and the check runs and statuses of its current head
(`hub.core_check`, the unique key `(repo_id, head_sha, kind, workflow, name)`)."""


@dataclass(frozen=True)
class Constraints:
    """The merge constraints of a workgroup in the clear (module docstring)."""

    passed_verdicts: int
    verdict_profile: str
    checks_green: bool
    github_approvals: int
    separate_duties: bool
    protected_branches: tuple[str, ...]


def view(row: Sequence[Any], newest: int) -> dict[str, Any]:
    """The answer form of kept constraints (`api/objects.json#/$defs/merge_constraints`)."""
    (_wg, _org, seq, event, verdicts, profile, green, approvals, separate, patterns, kind, by, at) = row[:13]
    return {
        "scope_seq": int(seq),
        "event_id": None if event is None else str(event),
        "merge_criteria": {
            "passed_verdicts": int(verdicts),
            "verdict_profile": str(profile),
            "checks_green": bool(green),
            "github_approvals": int(approvals),
        },
        "separate_duties": bool(separate),
        "protected_branches": list(patterns),
        "published_kind": str(kind),
        "published_by": str(by),
        "published_at": format_time(at),
        "current": int(seq) == newest,
    }


def newest(connection: Connection, wg: UUID) -> tuple[int, UUID | None]:
    """`(scope_seq, event ID)` of the newest settings event of the workgroup scope, `(0, None)` without one."""
    row = connection.execute(NEWEST, (wg,)).fetchone()
    return (0, None) if row is None else (int(row[0]), cast(UUID, row[1]))


def read(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/merge-constraints` (`wg:read`, module docstring)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    row = cast(tuple[Any, ...], connection.execute(_READ, {"wg": wg}).fetchone())
    seq = 0 if row[13] is None else int(row[13])
    return {"constraints": None if row[0] is None else view(row, seq), "newest_seq": seq}


def _audit(connection: Connection, row: Sequence[Any], *, actor_kind: str, actor: UUID, now: datetime) -> None:
    """One `workgroup.merge_constraints` row: the mirrored settings event and the constraints, the patterns by their
    number only (02-data-model.md section 2.9: no branch name in an audit row)."""
    found = view(row, int(row[2]))
    criteria = found["merge_criteria"]
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor,
            action=AUDIT,
            result="ok",
            org_id=cast(UUID, row[1]),
            wg_id=cast(UUID, row[0]),
            target_kind="workgroup",
            target_id=str(row[0]),
            detail={
                "scope_seq": found["scope_seq"],
                "passed_verdicts": criteria["passed_verdicts"],
                "verdict_profile": criteria["verdict_profile"],
                "checks_green": criteria["checks_green"],
                "github_approvals": criteria["github_approvals"],
                "separate_duties": found["separate_duties"],
                "protected_count": len(found["protected_branches"]),
            },
        ),
    )


def _same(row: Sequence[Any], constraints: Constraints) -> bool:
    return (int(row[4]), str(row[5]), bool(row[6]), int(row[7]), bool(row[8]), tuple(row[9])) == (
        constraints.passed_verdicts,
        constraints.verdict_profile,
        constraints.checks_green,
        constraints.github_approvals,
        constraints.separate_duties,
        constraints.protected_branches,
    )


def publish(
    connection: Connection,
    wg: UUID,
    *,
    scope_seq: int,
    event_id: UUID | None,
    constraints: Constraints,
    actor_kind: str,
    actor: UUID,
    now: datetime,
) -> dict[str, Any]:
    """Keep the constraints of the settings event `scope_seq`/`event_id` (module docstring, "Publish") after the
    caller's right was checked; the kept constraints."""
    if (scope_seq == 0) != (event_id is None):
        raise HubError("request_invalid", detail={"pointers": ["/event_id"]})
    org = cast(UUID, rights.wg_org(connection, wg))  # the workgroup exists: the caller's right passed, none is deleted
    # one publication of a workgroup at a time, so the newest event and the kept row are read together
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1316))", (str(wg),))
    if newest(connection, wg) != (scope_seq, event_id):
        raise HubError("conflict", detail={"reason": STALE})
    kept = connection.execute(f"SELECT {COLUMNS} FROM hub.wg_merge_constraints WHERE wg_id = %s", (wg,)).fetchone()
    if kept is not None and int(kept[2]) == scope_seq:
        if not _same(kept, constraints):
            raise HubError("conflict", detail={"reason": MISMATCH})
        unchanged()
        return view(kept, scope_seq)
    values = (
        wg,
        org,
        scope_seq,
        event_id,
        constraints.passed_verdicts,
        constraints.verdict_profile,
        constraints.checks_green,
        constraints.github_approvals,
        constraints.separate_duties,
        list(constraints.protected_branches),
        actor_kind,
        actor,
        now,
    )
    row = connection.execute(
        f"INSERT INTO hub.wg_merge_constraints ({COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id) DO UPDATE SET org_id = EXCLUDED.org_id, scope_seq = EXCLUDED.scope_seq,"
        " event_id = EXCLUDED.event_id, passed_verdicts = EXCLUDED.passed_verdicts,"
        " verdict_profile = EXCLUDED.verdict_profile, checks_green = EXCLUDED.checks_green,"
        " github_approvals = EXCLUDED.github_approvals, separate_duties = EXCLUDED.separate_duties,"
        " protected_branches = EXCLUDED.protected_branches, published_kind = EXCLUDED.published_kind,"
        " published_by = EXCLUDED.published_by, published_at = EXCLUDED.published_at"
        f" RETURNING {COLUMNS}",
        values,
    ).fetchone()
    done = cast(tuple[Any, ...], row)
    _audit(connection, done, actor_kind=actor_kind, actor=actor, now=now)
    return view(done, scope_seq)


def publish_user(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    scope_seq: int,
    event_id: UUID | None,
    constraints: Constraints,
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/merge-constraints` (`wg:write`, never a session)."""
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    return publish(
        connection,
        wg,
        scope_seq=scope_seq,
        event_id=event_id,
        constraints=constraints,
        actor_kind="user",
        actor=user,
        now=now,
    )


def publish_device(
    connection: Connection,
    device: UUID,
    wg: UUID,
    *,
    scope_seq: int,
    event_id: UUID | None,
    constraints: Constraints,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/device/workgroups/{wg}/merge-constraints` (`device:wg`: a device assigned to the workgroup, which holds
    its key)."""
    rights.require(connection, device, rights.DEVICE_WG, wg_id=wg, write=True)
    return publish(
        connection,
        wg,
        scope_seq=scope_seq,
        event_id=event_id,
        constraints=constraints,
        actor_kind="device",
        actor=device,
        now=now,
    )


# ---------------------------------------------------------------------------------------------- the check


def _pattern(pattern: str, *, fold: bool) -> re.Pattern[str]:
    text = pattern.casefold() if fold else pattern
    return re.compile("".join("[^/]*" if char == "*" else re.escape(char) for char in text))


def protected(base: str, patterns: Sequence[str]) -> bool:
    """The base matches a protected-branch pattern as the device matches it (`operations.rules.protected`), or without
    case (module docstring)."""
    name = base.removeprefix(HEADS)
    return any(
        _pattern(pattern, fold=False).fullmatch(name) is not None
        or _pattern(pattern, fold=True).fullmatch(name.casefold()) is not None
        for pattern in patterns
    )


def checks_state(found: Sequence[Sequence[Any]]) -> str:
    """The state of the check runs and statuses of a head as `hub.core_check` keeps them (`(kind, name, status,
    conclusion)`, a status's state its conclusion, `pending` while it is; `hubfacts.named_checks`), by the device's rule
    (`rules.checks.checks_state`)."""
    runs = [
        {"name": name, "status": state, "conclusion": conclusion}
        for kind, name, state, conclusion in found
        if kind == "check_run"
    ]
    statuses = [
        {"context": name, "state": "pending" if state == "pending" else conclusion}
        for kind, name, state, conclusion in found
        if kind == "status"
    ]
    return checks.checks_state(runs, statuses)


def _facts_refusal(
    row: Sequence[Any] | None, request: Pinned, green: bool, approvals: int, now: datetime
) -> str | None:
    """The refusal of the checks and approvals of exactly the pinned head on the hub's kept facts (module docstring)."""
    if row is None or row[0] != request.head_sha or not hubfacts.fresh(tuple(row[:10]), now):
        return UNREAD
    facts = row[2] if isinstance(row[2], dict) else {}
    if green:
        if row[10] is not True:
            return UNREAD
        if checks_state(row[11]) != "success":
            return NOT_GREEN
    if approvals > 0:
        counted = facts.get("approvals")
        if type(counted) is not int or counted < approvals:
            return APPROVALS
    return None


class KeptCriteria:
    """The check behind the seam `criteria` of the merge assessment (module docstring, "Check"): `(connection,
    request)` -> None when the workgroup's kept constraints hold for exactly the pinned head, else the reason. The
    freshness of the kept facts is judged on `clock`; without one (the module seam `engine.WORKGROUP_CRITERIA` before
    `engine.install` binds the hub's clock with `on`) on the wall clock in UTC."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self.clock = clock

    def on(self, clock: Callable[[], datetime]) -> KeptCriteria:
        """The same check on `clock`."""
        return KeptCriteria(clock)

    def now(self) -> datetime:
        return datetime.now(UTC) if self.clock is None else self.clock()

    def __call__(self, connection: Connection, request: Pinned) -> str | None:
        row = connection.execute(KEPT, (request.id,)).fetchone()
        if row is None or row[1] is None:
            return CRITERIA
        base, seq, verdicts, green, approvals, patterns, newest_seq = row
        if int(seq) != (0 if newest_seq is None else int(newest_seq)):
            return CRITERIA
        if protected(str(base), list(patterns)):
            return PROTECTED
        if int(verdicts) > 0:
            return VERDICTS
        if not green and int(approvals) == 0:
            return None
        facts = connection.execute(FACTS, (request.id,)).fetchone()
        return _facts_refusal(facts, request, bool(green), int(approvals), self.now())
