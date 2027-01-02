"""The merge constraints the hub keeps of every workgroup and applies to its own merges (ADR-1316 D-7, ADR-1660
section 5 as amended on 2026-12-19).

A workgroup's merge constraints - its merge criteria (`passed_verdicts`, `verdict_profile`, `checks_green`,
`github_approvals`), `separate_duties` and `protected_branches` - live in its `settings.workgroup` events, sealed with
the workgroup key, which the hub never holds. The hub keeps a copy in the clear (`hub.wg_merge_constraints`):

- **Selected**: the newest settings event of a workgroup is the one its clients and the runner take as its settings
  (ADR-039, `agent_platform.wgsettings.current`): the latest by the signed time `ts` and then by the event ID, among
  the events signed at most 120 seconds after the hub received them, whatever order they arrived in. The stored
  state names it (`hub.wg_merge_constraints_state.newest_seq`, `newest_ts`, `newest_id`; migration
  `20270101120000_merge_constraints_selected_event`), and every statement here reads it from there (`NEWEST`,
  `SELECTED`), so the hub never keeps or applies the constraints of another event than the one every member reads.
  The trigger of the kept row holds the stored state to that for every write of the row, also one of the hub code of
  the release before or of a restore (migration `20270101170500_merge_constraints_kept_follow_selected`): kept
  constraints of another event than the selected one make the workgroup `stale` at once and leave the selected event
  as it is, so its admins are told and its constraints are published again; while no event is selected only the
  constraints of no event (`scope_seq` 0) are `current`. The check reads the same (`SELECTED`): without a selected
  event it takes only kept constraints of `scope_seq` 0.
- **Publish** (`publish`): a person with `wg:write` who holds the workgroup key, never a session, publishes the
  constraints of the settings they saved, with the `scope_seq` and the ID of the settings event they mirror
  (`PUT /v1/workgroups/{wg}/merge-constraints`, the web client and `agent-platform wg settings` after every save, both
  through the Agent API). No device publishes them (KONZEPT E-88, ADR-1316: a device coordinates nothing, E-78): a
  workgroup no person published has no kept row, so the hub never hands its merges over and its finished links wait
  `constraints_unjudged` (fail-safe; WP-29a: no device merges). A workgroup without any settings event publishes
  `scope_seq` 0 without an event: the defaults. The hub accepts a publication only when it names exactly the selected
  `settings.workgroup` event of the workgroup scope (`newest`), else `409 conflict` with the reason
  `settings_stale`. The clear copy is bound to the sealed settings by their author (`hub.event.author_kind` and
  `author_id` of that event, which the hub verified when it took the event):
  - a person sets the row of an event only when the event's author is that person (`author_kind` `user`) or a connected
    agent of exactly that person (`author_kind` `agent`, `_own_agent`): an agent with an identity of its own signs the
    settings it saves under its own ID, and what it saves for its person takes effect like the person's own save. The
    hub reads whose agent it is from its own table (`hub.agent`), never from the request. Any other person's
    publication, and one for an event another person's agent or a session's agent wrote, only confirms the kept row,
    and without one it is `409 conflict` `not_settings_author`;
  - the constraints belong to the event by its signature (`reference`): a settings event names the digest of its merge
    constraints, in the form of the publication, in the signed header field `ref` (`mc1:` and the SHA-256 of their
    canonical JSON, 04-crypto.md section 1), which the hub verified with the event and stores in the clear
    (`hub.event.ref`). The hub sets the row of such an event only for a publication with exactly that digest; any
    other one sets nothing, disputes nothing and is `409 conflict` `constraints_not_of_event`: the author, or their
    agent, publishes the constraints of the saved settings. An event without the digest is one of a client from
    before it: a person's own one is set as the person publishes it. An agent's one is not taken any more
    (`409 client_outdated` at `POST /v1/events`, `agent_hub.events.store` check 6b, so the event selected before and
    its kept row stay); one stored before sets nothing (`settings_event_unbound`) - the person, or their agent with
    full access, saves the settings again with a current client, and a row kept for such an event before stays as
    it is;
  - the same rule holds at any later time, without a new settings event: the author, or their agent, publishes the
    newest event again to repair a publication that was lost or refused;
  - the same constraints again change nothing; other constraints for the same event, from anyone, dispute the row
    (`disputed_at`, audited as a `rejected` `workgroup.merge_constraints` row with `disputed`) and are answered
    `409 conflict` `constraints_mismatch`. A disputed row is never set again for its event: the check refuses the
    workgroup's merges with `merge_criteria` until the next settings event is published - fail closed, so the hub
    never merges on constraints that may be weaker than the sealed ones (ADR-1316 D-7).
  Every accepted change is audited (`AUDIT`) and its old values stay in `hub.row_history`.
- **Read** (`read`, `GET /v1/workgroups/{wg}/merge-constraints`, `wg:read`): the kept constraints, the newest settings
  event's `scope_seq`, whether they mirror it (`current`) and whether they are disputed (`disputed`), and as `state`
  what this means for the workgroup's merges (`agent_hub.mergepolicy.kept`): `current`, `disputed`, `stale` (the newest
  settings event has no kept constraints, only an older one or none at all) or `unpublished` (neither constraints nor
  a settings event). The state lies stored (`hub.wg_merge_constraints_state`, KONZEPT E-101): two triggers write it in
  the transaction of the settings event and of the publication or dispute that moves it (migration
  `20261231214800_merge_constraints_state`), and no read works it out.
- **Live** (`announce`): a settings event the hub took (`agent_hub.mergepolicy.signals`) and a publication that sets or
  disputes the kept constraints reach the open pages of the workgroup's readers at once as the frame
  `merge_constraints`.
- **Cause** (`causes`): why the constraints of a workgroup are not `current`, for every merge that waits or is refused
  for it, from the stored state; **alarm** (`agent_hub.notifications.constraints`): the organization's admins learn of
  it, whether a merge waits or not; and **resume** (`agent_hub.merging.resume`): a publication that makes them current
  takes up again the ordered merges refused for nothing else.
- **Check** (`KeptCriteria`): the seam of the merge assessment (`agent_hub.mergepolicy.engine.HubAssessor`, the
  argument `criteria`): for a merge request, None when every kept constraint of its workgroup holds for exactly its
  pinned head, else the reason. It never treats a missing fact as met and applies each constraint at least as strictly
  as the device's `agent_runner.reviews.criteria.refusal` and `github.merge`'s check of the protected branches:
  - `merge_criteria`: no constraints are kept for the workgroup, they mirror an older settings event than the newest
    the hub holds, or they are disputed;
  - `branch_protected`: the base matches a protected-branch pattern (`*` any characters but `/`, the device's
    `operations.rules.protected`), compared as written and without case - a protected base is never merged by the hub;
  - `merge_verdicts_unread`: the criteria ask for passed verdicts, which only the devices of the workgroup read (the
    parameters and results of `review.verdict` are sealed for the hub, and the hub keeps no verdict of its own), so
    the hub never counts one as met;
  - `separate_duties_unread`: `separate_duties` is on. It asks that no identity that made, pushed or rebased a commit
    of the head merges it. Since the owner's decision of 2026-12-19 on one App (ADR-1660 section 7) the hub merges as
    the same App of DFX Agent that also authors and pushes the agents' commits, and the hub keeps no record of who made
    or pushed the commits of a head, so it cannot show the rule holds and never counts it as met: such a workgroup's
    finished links wait `constraints_unjudged` and a person merges them (the owner's decision, ADR-1660 amendment of
    2026-12-19; no device merges since WP-29a);
  - `facts_unread`: checks or approvals are asked for and the hub's kept facts of the pull request
    (`hub.core_pull_facts`) are not fresh for exactly the pinned head (`agent_hub.automerge.hubfacts.fresh`), or its
    checks did not read in the build;
  - `checks_not_green`: `checks_green` and the state of every check run and status of exactly the head
    (`hub.core_check`, `rules.checks.checks_state`, the hub's own status left out as the device leaves it out, and the
    statuses of the heavy checks the kept facts of the head name, `rules.checks.without_heavy`, ADR-4552) is not
    `success` - also `none`, a head without any check;
  - `approvals_missing`: fewer approving GitHub reviews of exactly the head than `github_approvals`; the hub counts
    only approvers who may write the repository and no App (`hubfacts._approvals`), so never more than the device.
  The page and the approval route of a release ask the same judgement before the order (`hold_before_order`, ADR-1821
  section 12).
- **Judged** (`judged`): the workgroups among a set whose merges the check can pass at all - kept, current, undisputed
  constraints without passed verdicts and without separate duties -, in one statement for all of them
  (`JUDGED`). Auto-merge hands an ordered attempt to the hub's executor only for a link of such a workgroup
  (`agent_hub.automerge.store._hand_over`); every other link waits `constraints_unjudged` (WP-29a).

Scope: the constraints are a workgroup's and its organization's (`hub.wg_merge_constraints` by workgroup with its
organization, the check by the request's workgroup and organization, the facts by the organization's own kept
repository, `hub.core_repo` of that organization); no repository list, tenant name or host decides anything here.

Every statement reads by a primary key (the stored state, and `hub.event` by the `scope_seq` it names) and holds
100 ms (ADR-1191, hub-call inventory M60).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import hubfacts, mergerules
from agent_hub.automerge.rules import checks
from agent_hub.crypto.encoding import canonical, format_time
from agent_hub.errors import HubError
from agent_hub.mergepolicy.kept import UNPUBLISHED
from agent_hub.merging.policy import Pinned
from agent_hub.orgs import rights
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.pulls import leftovers
from agent_hub.stream import publish as live

Connection = psycopg.Connection[Any]
FRAME = "merge_constraints"
"""The live frame of a change of what the hub keeps (`announce`, 03-api.md section 5)."""
KIND = "settings.workgroup"
AUDIT = "workgroup.merge_constraints"
READ_AUDIT = "read.workgroup.merge_constraints"
MAX_PATTERNS = 100
"""At most this many protected-branch patterns, as the settings contract allows (`wgsettings.MAX_PATTERNS`)."""
STALE = "settings_stale"
MISMATCH = "constraints_mismatch"
NOT_AUTHOR = "not_settings_author"
NOT_OF_EVENT = "constraints_not_of_event"
"""A publication with other constraints than the digest its settings event names: nothing is kept and nothing is
disputed, and the publication with the constraints of the saved settings is taken (`MISMATCH` is a dispute, which
only a new settings event ends)."""
UNBOUND = "settings_event_unbound"
"""A publication for an agent's settings event that names no digest of its constraints: nobody sets its row, whoever
asks, and the settings saved again by a current client are published (`NOT_AUTHOR` is the event of somebody else)."""
CRITERIA = "merge_criteria"
PROTECTED = "branch_protected"
VERDICTS = "merge_verdicts_unread"
DUTIES = "separate_duties_unread"
UNREAD = "facts_unread"
NOT_GREEN = "checks_not_green"
APPROVALS = "approvals_missing"
REASONS = (CRITERIA, PROTECTED, VERDICTS, DUTIES, UNREAD, NOT_GREEN, APPROVALS)
"""Every reason of the check (module docstring), in the order it is checked."""
HEADS = "refs/heads/"
BOUND = "mc1:"
"""What the `ref` of a settings event begins with when it names the digest of its merge constraints (`reference`)."""
_BOUND_RE = re.compile(re.escape(BOUND) + "[0-9a-f]{64}")
"""Such a `ref`, whole (the pattern of `agent_hub.events.store.CONSTRAINTS_REF_RE`, which refuses an agent's new
settings event without one)."""

COLUMNS = (
    "wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile, checks_green, github_approvals,"
    " separate_duties, protected_branches, published_kind, published_by, published_at, disputed_at"
)
NEWEST = (
    "SELECT e.scope_seq, e.id, e.author_kind, e.author_id, e.ref FROM hub.wg_merge_constraints_state s"
    " JOIN hub.event e ON e.scope_id = s.wg_id AND e.scope_seq = s.newest_seq AND e.id = s.newest_id"
    " WHERE s.wg_id = %s"
)
"""The selected settings event of a workgroup scope, its author and its signed `ref`: the one the stored state names
(`SELECTED`), by two primary keys."""
SELECTED = (
    "(SELECT CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END FROM hub.wg_merge_constraints_state s"
    " WHERE s.wg_id = {wg})"
)
"""The `scope_seq` of the settings event a workgroup's clients select (module docstring, "Selected"): 0 while the
stored state names no selected event, whatever number it holds, and NULL without a stored state. So the check and
`JUDGED` take kept constraints of an event with a number only for exactly the selected event. The primary key of
`hub.wg_merge_constraints_state`."""
OWN_AGENT = (
    "SELECT 1 FROM hub.agent a WHERE a.id = %s AND a.user_id = %s AND (a.session_id IS NULL OR EXISTS (SELECT 1"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.id = a.session_id AND t.agent_profile->>'name' = %s))"
)
"""A connected agent of a user (`_own_agent`), by the primary keys of the agent, its session and the session's task."""
_READ = (
    f"SELECT {', '.join(f'c.{column.strip()}' for column in COLUMNS.split(','))}, s.newest_seq, s.state"
    " FROM (SELECT 1) one LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = %(wg)s"
    " LEFT JOIN hub.wg_merge_constraints_state s ON s.wg_id = %(wg)s"
)
"""The kept constraints of a workgroup (none: nulls) with the newest settings event's `scope_seq` and the stored state
(none: nulls, a workgroup without settings event and publication): two primary keys."""
KEPT = (
    "SELECT m.base, c.scope_seq, c.passed_verdicts, c.checks_green, c.github_approvals, c.protected_branches,"
    " " + SELECTED.format(wg="m.wg_id") + ", c.disputed_at IS NOT NULL, c.separate_duties"
    " FROM hub.merge_request m LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = m.wg_id AND c.org_id = m.org_id"
    " WHERE m.id = %s"
)
"""A merge request's base, the kept constraints of its workgroup and the newest settings event of the workgroup. The
kept row must be of the request's own organization as well as its workgroup, so no organization's constraints ever
stand for a request of another organization (a workgroup belongs to one organization, and `publish` keeps that one)."""
KEPT_BEFORE = (
    "SELECT %(base)s::text, c.scope_seq, c.passed_verdicts, c.checks_green, c.github_approvals, c.protected_branches,"
    " " + SELECTED.format(wg="%(wg)s") + ", c.disputed_at IS NOT NULL, c.separate_duties"
    " FROM (SELECT 1) one LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = %(wg)s AND c.org_id = %(org)s"
)
"""The row of `KEPT` for a merge the workgroup has not ordered yet (`hold_before_order`)."""
JUDGED = (
    "SELECT c.wg_id FROM hub.wg_merge_constraints c WHERE c.wg_id = ANY(%s::uuid[])"
    " AND c.disputed_at IS NULL AND c.passed_verdicts = 0 AND NOT c.separate_duties"
    " AND c.scope_seq = COALESCE(" + SELECTED.format(wg="c.wg_id") + ", 0)"
)
"""The workgroups among a set whose kept constraints the check can pass at all (`judged`): by the primary keys of
`hub.wg_merge_constraints` and of the stored state."""
CAUSES = "SELECT wg_id, state, newest_seq, since FROM hub.wg_merge_constraints_state WHERE wg_id = ANY(%s::uuid[])"
"""The stored states of a set of workgroups (`causes`): the primary key."""
_FACTS = (
    "SELECT p.head_sha, f.head_sha, "
    # the facts with whether a rule of the notice selects the repository now (`hubfacts.evidence_owed`)
    + mergerules.with_notice("f.facts", "f.repo_id")
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(k.kind, k.name, k.status, k.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check k WHERE k.repo_id = r.id AND k.head_sha = p.head_sha AND k.kind IN ('check_run', 'status'))"
)
FACTS = _FACTS + (
    " FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE m.id = %s"
)
"""The hub's kept facts of a merge request's pull request and the check runs and statuses of its current head
(`hub.core_check`, the unique key `(repo_id, head_sha, kind, workflow, name)`)."""
FACTS_BEFORE = _FACTS + (
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The row of `FACTS` for a pull request without a merge request (`hold_before_order`)."""


@dataclass(frozen=True)
class Constraints:
    """The merge constraints of a workgroup in the clear (module docstring)."""

    passed_verdicts: int
    verdict_profile: str
    checks_green: bool
    github_approvals: int
    separate_duties: bool
    protected_branches: tuple[str, ...]


@dataclass(frozen=True)
class Newest:
    """The selected settings event of a workgroup scope (`newest`, module docstring "Selected"): `scope_seq` 0 and no
    event without one. `bound` is the digest of its merge constraints its signed `ref` names (`reference`), None for
    an event that names none."""

    scope_seq: int
    event_id: UUID | None
    author_kind: str | None
    author_id: UUID | None
    bound: str | None = None


@dataclass(frozen=True)
class Cause:
    """What the hub keeps of a workgroup for its newest settings event (`causes`): the `state` (`kept.STATES`), the
    event's `scope_seq` (0 without one) and since when the state holds for it (None while it is `unpublished`)."""

    state: str
    scope_seq: int
    since: datetime | None


NOTHING = Cause(UNPUBLISHED, 0, None)
"""The state of a workgroup without a stored one: neither a settings event nor a publication."""


@dataclass(frozen=True)
class Publication:
    """What a publication did (`publish`): the workgroup's organization, the kept constraints - None when it disputed
    them now: the caller commits the dispute and answers `409 conflict` `constraints_mismatch` (`answer`) - and whether
    it changed what the hub keeps (`announce`)."""

    org: UUID
    kept: dict[str, Any] | None
    changed: bool


def view(row: Sequence[Any], newest: int) -> dict[str, Any]:
    """The answer form of kept constraints (`api/objects.json#/$defs/merge_constraints`)."""
    (_wg, _org, seq, event, verdicts, profile, green, approvals, separate, patterns, kind, by, at, disputed) = row[:14]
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
        "disputed": disputed is not None,
    }


def newest(connection: Connection, wg: UUID) -> Newest:
    """The selected settings event of the workgroup scope with its author (`Newest`)."""
    row = connection.execute(NEWEST, (wg,)).fetchone()
    if row is None:
        return Newest(0, None, None, None)
    ref = row[4] if isinstance(row[4], str) and _BOUND_RE.fullmatch(row[4]) is not None else None
    return Newest(int(row[0]), cast(UUID, row[1]), str(row[2]), cast(UUID, row[3]), ref)


def reference(constraints: Constraints) -> str:
    """The `ref` of a settings event with these merge constraints (module docstring, "Publish"): `BOUND` and the
    SHA-256, in hex, of the canonical JSON of the publication's `merge_criteria`, `separate_duties` and
    `protected_branches`, the patterns in their order. Twin of `agent_platform.wgsettings.constraints_ref` and of
    `constraintsRef` of the web client."""
    named = {
        "merge_criteria": {
            "passed_verdicts": constraints.passed_verdicts,
            "verdict_profile": constraints.verdict_profile,
            "checks_green": constraints.checks_green,
            "github_approvals": constraints.github_approvals,
        },
        "separate_duties": constraints.separate_duties,
        "protected_branches": list(constraints.protected_branches),
    }
    return BOUND + hashlib.sha256(canonical(named)).hexdigest()


def read(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/merge-constraints` (`wg:read`, module docstring)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    row = cast(tuple[Any, ...], connection.execute(_READ, {"wg": wg}).fetchone())
    seq = 0 if row[14] is None else int(row[14])
    found = None if row[0] is None else view(row, seq)
    return {"constraints": found, "newest_seq": seq, "state": UNPUBLISHED if row[15] is None else str(row[15])}


def _own_agent(connection: Connection, agent: UUID | None, user: UUID) -> bool:
    """Whether `agent` is a connected agent of exactly `user` that acts for them, by the hub's own rows: an agent
    paired from a computer of the user, or their hosted orchestrator (ADR-1528, the definition of
    `agent_hub.modes.choice.session_agent`). An agent of any other session is none: a session never publishes, so an
    event it wrote is not published for it either. Whether the agent is still connected is not asked: the hub verified
    the event when it took it, and the publication is the user's own, so it can be repaired after the agent left."""
    return connection.execute(OWN_AGENT, (agent, user, ORCHESTRATOR)).fetchone() is not None


def _author(connection: Connection, found: Newest, actor: UUID) -> bool:
    """Whether `actor` may set the row of the newest settings event (module docstring, "Publish")."""
    if found.scope_seq == 0:
        return True
    if found.author_kind == "user":
        return found.author_id == actor
    return found.author_kind == "agent" and _own_agent(connection, found.author_id, actor)


def _detail(constraints: Constraints, scope_seq: int) -> dict[str, Any]:
    return {
        "scope_seq": scope_seq,
        "passed_verdicts": constraints.passed_verdicts,
        "verdict_profile": constraints.verdict_profile,
        "checks_green": constraints.checks_green,
        "github_approvals": constraints.github_approvals,
        "separate_duties": constraints.separate_duties,
        "protected_count": len(constraints.protected_branches),
    }


def _of(row: Sequence[Any]) -> Constraints:
    return Constraints(int(row[4]), str(row[5]), bool(row[6]), int(row[7]), bool(row[8]), tuple(row[9]))


def _audit(
    connection: Connection,
    wg: UUID,
    org: UUID,
    detail: dict[str, Any],
    *,
    actor_kind: str,
    actor: UUID,
    now: datetime,
    result: str = "ok",
) -> None:
    """One `workgroup.merge_constraints` row: the mirrored settings event and the constraints, the patterns by their
    number only (02-data-model.md section 2.9: no branch name in an audit row)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor,
            action=AUDIT,
            result=result,
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail=detail,
        ),
    )


_DISPUTE = "UPDATE hub.wg_merge_constraints SET disputed_at = %s WHERE wg_id = %s"
KEPT_FIRST = "LOCK TABLE hub.wg_merge_constraints IN ROW EXCLUSIVE MODE"
"""The lock a publication's write of the kept row takes, taken before the publication reads the stored state
(`NEWEST`): a publication takes the kept rows and then the stored state, as a run of the migrations does (migration
`20270101115900_merge_constraints_kept_rows_first`). So a publication that begins beside such a run waits here, holds
nothing of the stored state while it waits, and goes on when the run ends. The mode is the one of the write itself, so
publications of other workgroups, reads and the taking of a settings event go on beside it."""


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
) -> Publication:
    """Keep the constraints of the settings event `scope_seq`/`event_id` (module docstring, "Publish") after the
    caller's right was checked (`Publication`)."""
    if (scope_seq == 0) != (event_id is None):
        raise HubError("request_invalid", detail={"pointers": ["/event_id"]})
    org = cast(UUID, rights.wg_org(connection, wg))  # the workgroup exists: the caller's right passed, none is deleted
    # one publication of a workgroup at a time, so the newest event and the kept row are read together
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1316))", (str(wg),))
    connection.execute(KEPT_FIRST)
    found = newest(connection, wg)
    if (found.scope_seq, found.event_id) != (scope_seq, event_id):
        raise HubError("conflict", detail={"reason": STALE})
    kept = connection.execute(f"SELECT {COLUMNS} FROM hub.wg_merge_constraints WHERE wg_id = %s", (wg,)).fetchone()
    if kept is not None and int(kept[2]) == scope_seq:
        if kept[13] is not None:
            # disputed for this event already: nothing sets it again before the next settings event
            raise HubError("conflict", detail={"reason": MISMATCH})
        if _of(kept) == constraints:
            unchanged()
            return Publication(org, view(kept, scope_seq), changed=False)
        wait_audit_lock(connection)  # before the stored state, as below
        # other constraints for the same event: one of the publications is not what the sealed settings hold, and the
        # hub cannot tell which, so it trusts neither (fail closed, module docstring)
        connection.execute(_DISPUTE, (now, wg))
        _audit(
            connection,
            wg,
            org,
            {**_detail(constraints, scope_seq), "disputed": True},
            actor_kind=actor_kind,
            actor=actor,
            now=now,
            result="rejected",
        )
        return Publication(org, None, changed=True)
    if not _author(connection, found, actor):
        # a person who wrote the settings event neither themselves nor through their connected agent sets nothing for it
        raise HubError("conflict", detail={"reason": NOT_AUTHOR})
    if found.bound is None:
        if found.author_kind == "agent":
            # an agent's event that names no digest of its constraints sets nothing: the settings are saved again
            raise HubError("conflict", detail={"reason": UNBOUND})
    elif found.bound != reference(constraints):
        # not the constraints the event was signed with: nothing is set for it, and nothing is disputed
        raise HubError("conflict", detail={"reason": NOT_OF_EVENT})
    # the audit lock before the row of the stored state, which the write below takes (its trigger): a transaction that
    # takes a settings event holds the audit lock when its own trigger asks for that row, so the other order would close
    # a circle
    wait_audit_lock(connection)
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
        None,
    )
    row = connection.execute(
        f"INSERT INTO hub.wg_merge_constraints ({COLUMNS})"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id) DO UPDATE SET org_id = EXCLUDED.org_id, scope_seq = EXCLUDED.scope_seq,"
        " event_id = EXCLUDED.event_id, passed_verdicts = EXCLUDED.passed_verdicts,"
        " verdict_profile = EXCLUDED.verdict_profile, checks_green = EXCLUDED.checks_green,"
        " github_approvals = EXCLUDED.github_approvals, separate_duties = EXCLUDED.separate_duties,"
        " protected_branches = EXCLUDED.protected_branches, published_kind = EXCLUDED.published_kind,"
        " published_by = EXCLUDED.published_by, published_at = EXCLUDED.published_at,"
        " disputed_at = EXCLUDED.disputed_at"
        f" RETURNING {COLUMNS}",
        values,
    ).fetchone()
    done = cast(tuple[Any, ...], row)
    _audit(connection, wg, org, _detail(constraints, scope_seq), actor_kind=actor_kind, actor=actor, now=now)
    return Publication(org, view(done, scope_seq), changed=True)


def announce(org: UUID, wg: UUID) -> None:
    """Tell the open pages of the workgroup's readers after the commit that the state of the kept constraints changed
    (live frame `merge_constraints`, content-free: the page reads `GET /v1/workgroups/{wg}/merge-constraints` again): a
    settings event was taken (`agent_hub.mergepolicy.signals`), or a publication set or disputed them
    (`Publication.changed`, the route)."""
    live.publish(live.Audience("org", org), FRAME, {"org_id": str(org), "wg_id": str(wg)}, wg_id=wg)


def answer(published: Publication) -> dict[str, Any]:
    """The answer of a publication after its transaction committed: the kept constraints, or `409 conflict`
    `constraints_mismatch` for a publication that disputed them (`publish`)."""
    if published.kept is None:
        raise HubError("conflict", detail={"reason": MISMATCH})
    return published.kept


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
) -> Publication:
    """`PUT /v1/workgroups/{wg}/merge-constraints` (`wg:write`, never a session; module docstring, "Publish")."""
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


def checks_state(found: Sequence[Sequence[Any]], heavy: frozenset[str] = frozenset()) -> str:
    """The state of the check runs and statuses of a head as `hub.core_check` keeps them (`(kind, name, status,
    conclusion)`, a status's state its conclusion, `pending` while it is; `hubfacts.named_checks`), by the device's rule
    (`rules.checks.checks_state`), without the statuses of the contexts `heavy` (`rules.checks.without_heavy`)."""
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
    return checks.checks_state(runs, checks.without_heavy(statuses, heavy))


State = tuple[str, bool | None]
"""One constraint by its reason: whether it holds, None while the hub cannot tell."""


def fact_states(
    row: Sequence[Any] | None, head_sha: str, green: bool, approvals: int, now: datetime, *, repo: str | None = None
) -> tuple[State, ...]:
    """Each constraint on the checks and approvals of exactly the head `head_sha` by itself, on the hub's kept facts
    (a row of `FACTS`; module docstring; `repo` the pull request's repository for `hubfacts.fresh`), in the order it is
    checked. A constraint the workgroup does not ask for holds."""
    if not green and approvals <= 0:
        return ((UNREAD, True), (NOT_GREEN, True), (APPROVALS, True))
    if row is None or row[0] != head_sha or not hubfacts.fresh(tuple(row[:10]), now, repo=repo):
        return ((UNREAD, False), (NOT_GREEN, None if green else True), (APPROVALS, None if approvals > 0 else True))
    facts = row[2] if isinstance(row[2], dict) else {}
    read = not green or row[10] is True
    state = checks_state(row[11], leftovers.of_facts(facts)) if green and read else None
    passed = (state == "success" if read else None) if green else True
    counted = facts.get("approvals")
    enough = approvals <= 0 or (type(counted) is int and counted >= approvals)
    return ((UNREAD, read), (NOT_GREEN, passed), (APPROVALS, enough))


def refusal(states: Sequence[State]) -> str | None:
    """The reason of the first constraint that is known not to hold, None when there is none. A constraint that is None
    stands behind the one that says why the hub cannot tell, which does not hold."""
    return next((reason for reason, holds in states if holds is False), None)


def _facts_refusal(
    row: Sequence[Any] | None, request: Pinned, green: bool, approvals: int, now: datetime
) -> str | None:
    """The refusal of the checks and approvals of exactly the pinned head on the hub's kept facts (module docstring)."""
    return refusal(fact_states(row, request.head_sha, green, approvals, now, repo=request.repo))


def _hold(
    kept: Sequence[Any] | None,
    facts: Callable[[], Sequence[Any] | None],
    request: Pinned,
    now: datetime,
    *,
    green: bool,
) -> str | None:
    """The one judgement of the kept constraints for exactly the pinned head (module docstring, "Check"), before the
    order and at the merge alike: None when they hold, else the reason. `kept` is a row of `KEPT`, `facts` reads one of
    `FACTS` and is asked only when checks or approvals are; without `green` the checks are left out."""
    refused = _kept_refusal(kept)
    asked = green and kept is not None and bool(kept[3])
    if refused is not None or kept is None or (not asked and int(kept[4]) == 0):
        return refused  # refused on the kept constraints, or neither checks nor approvals asked for: no facts read
    return _facts_refusal(facts(), request, asked, int(kept[4]), now)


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
        return hold_but_checks(connection, request, self.now(), green=True)


def hold_but_checks(connection: Connection, request: Pinned, now: datetime, *, green: bool) -> str | None:
    """`KeptCriteria` for a release (ADR-1821 section 12, `agent_hub.release.exception.excepted`): None when the kept
    constraints of the workgroup hold for exactly the pinned head, else the reason. Its checks are asked only with
    `green`, for a release that excepts none; the logged exception judges the open ones itself."""
    kept = connection.execute(KEPT, (request.id,)).fetchone()
    return _hold(kept, lambda: connection.execute(FACTS, (request.id,)).fetchone(), request, now, green=green)


def hold_before_order(connection: Connection, wg: UUID, request: Pinned, now: datetime, *, green: bool) -> str | None:
    """`hold_but_checks` for a merge the workgroup `wg` has not ordered yet, so that the release page and the approval
    route name before the click what the executor would refuse the order for (ADR-1821 section 12): `request` pins the
    organization, repository, number, base and head, and its ID is not read."""
    named = {"wg": wg, "org": request.org, "base": request.base, "repo": request.repo, "number": request.number}
    kept = connection.execute(KEPT_BEFORE, named).fetchone()
    return _hold(kept, lambda: connection.execute(FACTS_BEFORE, named).fetchone(), request, now, green=green)


def kept_states(row: Sequence[Any] | None) -> tuple[State, ...]:
    """Each of a workgroup's kept constraints that needs no fact of the head by itself (a row of `KEPT`), in the order
    it is checked: kept, current and undisputed at all, the base not protected, no passed verdicts and no separate
    duties. While the first does not hold, the hub does not know the others."""
    if row is None or row[1] is None:
        return ((CRITERIA, False), (PROTECTED, None), (VERDICTS, None), (DUTIES, None))
    base, seq, verdicts, _green, _approvals, patterns, newest_seq, disputed, separate = row
    if int(seq) != (0 if newest_seq is None else int(newest_seq)) or disputed:
        return ((CRITERIA, False), (PROTECTED, None), (VERDICTS, None), (DUTIES, None))
    return (
        (CRITERIA, True),
        (PROTECTED, not protected(str(base), list(patterns))),
        (VERDICTS, int(verdicts) <= 0),
        (DUTIES, not separate),
    )


def _kept_refusal(row: Sequence[Any] | None) -> str | None:
    """The refusal of a request on its workgroup's kept constraints alone (`KEPT`, module docstring), before any fact
    of the head: none kept, stale or disputed, a protected base, passed verdicts or separate duties."""
    return refusal(kept_states(row))


def causes(connection: Connection, wgs: Iterable[UUID]) -> dict[UUID, Cause]:
    """The stored state of each of `wgs` (`Cause`, `NOTHING` without one), in one statement (`CAUSES`); empty for no
    workgroup without one."""
    wanted = sorted(set(wgs), key=str)
    if not wanted:
        return {}
    found = {
        cast(UUID, wg): Cause(str(state), int(seq), cast(datetime, since))
        for wg, state, seq, since in connection.execute(CAUSES, (wanted,)).fetchall()
    }
    return {wg: found.get(wg, NOTHING) for wg in wanted}


SETTLED = "SELECT pg_catalog.pg_advisory_xact_lock_shared(hashtextextended(%s::text, 1316))"
"""Wait for a publication of the workgroup that is on its way (`publish` holds the lock until its commit), and let none
begin before this transaction ends (`settled_cause`)."""


def settled_cause(connection: Connection, wg: UUID) -> Cause:
    """The stored state of a workgroup for a merge that is about to be refused for it (`merging.executor`): a
    publication either committed before this read, which then sees it, or takes up the refused merge again after this
    transaction (`agent_hub.merging.resume`), so none falls between the two."""
    connection.execute(SETTLED, (str(wg),))
    return causes(connection, [wg])[wg]


def judged(connection: Connection, wgs: Iterable[UUID]) -> set[UUID]:
    """The workgroups among `wgs` whose merges the check can pass at all (module docstring, "Judged"), in one
    statement (`JUDGED`); empty for no workgroup without a statement."""
    wanted = sorted(set(wgs), key=str)
    if not wanted:
        return set()
    return {cast(UUID, row[0]) for row in connection.execute(JUDGED, (wanted,)).fetchall()}
