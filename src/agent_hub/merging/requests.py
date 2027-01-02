"""Merge requests (ADR-1660 sections 2 and 3): one pinned merge.

A person asks the hub to merge pull request `number` of `repo` into `base` at exactly `head_sha`. The request is pinned
to the organization and workgroup of the route, the repository, number, base and head, the person (`actor_id`), the
covering grant (`grant_id`) and the trusted policy version the hub held then (`policy_version`). It is accepted only
when the hub's own records (ADR-1137, no GitHub read) show:

- the repository is in the organization's scope - the hub keeps it for the organization, listed and coordinated
  (`PULL`; no list of repositories in the merge path decides, the reader of ADR-1137 keeps the set); the pull request
  is linked to a
  task of this workgroup - otherwise `404 not_found`, never a hint that it exists elsewhere;
- the pull request is open, into `base`, at `head_sha` - else `409 conflict` with the reason `not_open`,
  `base_mismatch` or `stale_head`;
- a grant covers person, repository and base (`403 forbidden`, reason `no_grant`) - an active admin of the organization
  needs none into a base that is no release branch, and the request then names no grant (`grants.admin_merges`,
  ADR-1660, amendment of 2026-12-29) -, and the organization is not frozen (`409 conflict`, reason `frozen`).

`idempotency_key` makes a repetition safe: the same actor with the same key and the same pinned fields answers the
first request unchanged; the same key with other fields is `409 conflict` `idempotency_mismatch`. At most one live
request of an organization exists per pull request (`409 conflict` `duplicate`; the unique index `merge_request_live`
decides, also between two concurrent requests). A request of the hub that only waits in the queue makes room for a
person's (`_end_hub_wait`).

Who may ask (ADR-1905, the owner's decision of 2026-12-21): the person, through the web client, the agent tool, a
locally connected agent or the person's hosted orchestrator (ADR-1528) on this route; an agent acting as a session is
still refused here (`403 mode_needs_instruction`, also its cancel), because a session asks through its own, narrower
path: its operation `github.merge` (`for_task`). That path pins the request to the task owner, the person the session
acts for (KONZEPT E-72), and admits only what an authorized integration-branch merge of the session's own work is:

- the pull request is the session's own task's - linked by its title or a working role, never by a read or a comment
  alone (`OWN`) -, never another task's of the workgroup (`not_found`);
- its base is no release base (`release_pull`); a release stays the person's route of ADR-1821;
- the person's explicit authorization holds: the person's own merge grant of exactly the repository and base (a grant
  set for that person, never a role or a membership, also for an admin), and the person's write rights (H2 of the
  registration); the session's rights profile allows `github.merge` (H2b);
- the person's opt-outs hold: no link of the pull request is set `off` (`opt_out`, `hub.pr_link_auto_merge`: the link
  the registration names by its tag, and every link of every session and task the hub keeps for the pull request,
  `PULL_OFF`) and the workgroup's auto-merge switch is not switched off (`switch_off`, the emergency stop of ADR-695);
- the organization is not frozen, the head is the hub's, no request of the pull request is live, as for every request.

Its answer is pinned once (`hub.merge_operation`, `pin`): a repetition of the registration answers it (`pinned`) and
never asks again, also after a grant arrived meanwhile.

The hub's automatic paths enter the same queue through `enqueue_automatic` (`actor_kind` `hub`), pinned the same way.

A merge into `main` of `dfxswiss/agent` is never asked here (ADR-1821 section 5): the one insert of every path
(`_insert`) refuses it `403 forbidden` with the reason `release_approval_required` for every origin but `release`, and
`create` refuses it before it looks for a grant; only its release approval orders it (`insert_release`,
`agent_hub.release.approvals`).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AuditRow, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import release_hold
from agent_hub.coordinator import noted
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.mergepolicy import assess as merge_assess
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.mergepolicy import kept
from agent_hub.merging import ENDED_SHOWN, REPO_NAME, basewait, freeze, grants, is_release, pages, policy
from agent_hub.orgs import rights
from agent_hub.personacts.outcomes import WROTE_NOTHING
from agent_hub.pulls import held  # imports nothing of the hub
from agent_hub.records import outside as outside_records  # imports nothing of the merging area
from agent_hub.release import text as release_text

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.merging")
AUDIT = "pr.merge_request"
READ_AUDIT = "read.workgroup.merge_requests"
OUTSIDE = policy.OUTSIDE
"""The origin of the hub's merge of a pull request outside the core repositories (`agent_hub.records.outside_merge`,
switch `pull_records_outside_hub`): its facts are the row of `hub.pull_record_pull` (`OUTSIDE_PULL`), not `PULL`."""
API = "api"
"""The origin of a merge a person ordered through the Agent API (`create`, `for_task`)."""
COORDINATOR = "coordinator"
"""The origin of a merge the hub's pull request orchestration hands over (ADR-1661 step 4, `agent_hub.prflow.handoff`):
its assessor reads no link, so the executor checks what a link asks for (`coordinator_hold`)."""
OWNER = "owner"
"""The origin of the hub's merge of a finished pull request of a person whose pull requests it merges at once and that
no task links (`agent_hub.automerge.unlinked`, the owner's decision of 2026-12-28): pinned to the organization's default
workgroup, which stands for the link (`OWNER_PULL`); a head is asked again only after a refusal whose reason passes, at
most three times (`agent_hub.automerge.unlinked.head_asked`, `merge_request_owner_head`)."""
AUTOMATIC = frozenset({"auto_merge", "merge_order", COORDINATOR, OUTSIDE, OWNER})
LIVE_SHOWN = 500
"""The newest live requests `list_requests` answers; `cut` says when older live ones were left out."""
COLUMNS = (
    "id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id, order_id,"
    " policy_version, idempotency_key, state, reason, cancel_requested, attempts, lease_until, merge_sha, created_at,"
    " updated_at, ended_at, claim_id, enqueued_at, looked_at, blockers"
)
BLOCKERS_MAX = 20
"""The most codes `blockers` holds (migration `20261219171500_merge_request_blockers`)."""
REASON_TEXTS: dict[str, str] = {
    "no_grant": "No merge grant covers you, this repository and this base.",
    "rights_lost": "The person who asked no longer has the rights the merge needs.",
    "grant_revoked": "The merge grant that covered the request was revoked or ended.",
    "switch_off": "The workgroup's auto-merge switch is off.",
    "order_ended": "The merge order of the request ended.",
    "opt_out": "A link of the pull request is set off for auto-merge.",
    "task_closed": "No open task of the workgroup holds a link that auto-merge would still take.",
    "no_merge_account": "The workgroup has no merge account.",
    "link_conditions": "A link of the pull request has conditions of its own, which auto-merge judges.",
    "link_opened": "A task link of the pull request is open again; auto-merge of that link decides it.",
    "owner_changed": "The merge owner's exemption no longer holds; the hub assesses the head again.",
    "review_rule_changed": "Review 2 no longer follows the merge; the hub assesses the head again.",
    "pull_unknown": "The hub no longer keeps the pull request linked to the workgroup.",
    "not_open": "The pull request is not open.",
    "base_mismatch": "The base of the pull request changed.",
    "stale_head": "The head of the pull request moved; ask again for the new head.",
    "assessment_unavailable": "The hub's merge assessment is not in place.",
    "policy_changed": "The hub's merge policy changed since the request; ask again.",
    "assessment_failed": "The hub's merge assessment does not pass this head.",
    "merge_criteria": "The hub keeps no current, undisputed merge criteria of the workgroup.",
    # why, and what repairs it: named behind `merge_criteria` (`merging.executor._with_cause`)
    **{code: kept.REPAIRS[state] for state, code in kept.BLOCKERS.items()},
    "branch_protected": "The workgroup's settings protect the base branch.",
    "merge_verdicts_unread": "The workgroup's criteria ask for passed verdicts, which the hub cannot count.",
    "separate_duties_unread": "The workgroup asks for separate duties, which the hub cannot show for its merges.",
    "facts_unread": "The hub has no fresh checks or approvals of exactly this head.",
    "facts_pending": "The hub had no fresh facts of this head within 30 minutes.",
    "checks_not_green": "Not every check of exactly this head is green.",
    "approvals_missing": "Fewer approving GitHub reviews of this head than the workgroup asks for.",
    "github_approval_pending": "The release waits for the GitHub approval of its commit.",
    "review_not_connected": "The central executor cannot use the platform's GitHub App; an operator releases it once.",
    "review_no_access": "The platform's GitHub App may not write reviews in this repository.",
    "review_refused": "GitHub refused the approving review of the platform's GitHub App.",
    "review_stale": "The release pull request moved before its GitHub approval; approve the new release.",
    "review_invalid": "The device could not verify the release approval; approve this release again.",
    "review_unreachable": "GitHub did not answer the approving review; approve this release again.",
    "review_facts_missing": "The hub had no fresh facts of the pull request in time; approve this release again.",
    "review_unanswered": "No device gave the GitHub approval in time; approve this release again.",
    "exception_mismatch": "The checks that did not pass are other or worse than the approval excepted.",
    "exception_not_admin": "The person who excepted the open checks is no admin of the organization now.",
    "github_rules_unread": "The hub has no fresh read of what GitHub requires on this base.",
    "github_requires_checks": "GitHub itself requires a check of this head that did not pass.",
    "github_unclear": "GitHub did not say whether it merges this head.",
    "github_blocked": "A rule of GitHub holds the merge.",
    "github_behind": "GitHub wants the head brought up to date with its base first.",
    "review_missing": "The approving GitHub review of this head is missing.",
    "github_refused": "GitHub refused the merge.",
    "workflows_permission_missing": (
        "The hub lacks the workflows permission for this merge, which changes or may change a workflow file."
    ),
    "merge_unconfirmed": (
        "The merge may have gone through, but GitHub refused it or no longer held it in its merge queue; the hub waits"
        " up to 10 minutes for its own facts to show it, and without them this request stays unconfirmed, and"
        " auto-merge may ask again with a new request."
    ),
    "merge_unconfirmed_workflows": (
        "GitHub refused a merge for the workflows permission that may have gone through; the hub waits up to 10 minutes"
        " for its own facts to show it."
    ),
    "attempts_exhausted": "The merge did not go through after three attempts.",
    "superseded": "This merge only waited; the merge a person asked for took its place.",
    "base_taking": (
        "The base changed files this pull request changes too; the hub merges the base into it, and its light checks"
        " run again before the merge."
    ),
    "base_place": (
        "Another pull request that changes one of the same files goes first: the hub ordered the merge of the base into"
        " it, and its light checks have to pass again. This one follows by itself; each such place is held for 30"
        " minutes at most."
    ),
    "base_session": (
        "The base changed files this pull request changes too; the hub merges the base into it once the session or the"
        " conflict order that works on its branch is done."
    ),
    "base_unread": "The hub could not read whether the base changed the same files; it reads again every minute.",
    "base_unconfirmed": (
        "The hub ordered the merge of the base into this pull request, but no new head came within 10 minutes. It"
        " orders nothing more until the pull request or its base moves; 30 minutes after the order the merge request"
        " ends, and the base has to be merged into the pull request."
    ),
    "base_rounds": (
        "The base changed the same files again after the hub merged it into this pull request three times; the merge"
        " waits for a new push."
    ),
    "base_unwritable": (
        "The base changed files this pull request changes too, and the hub cannot write to its branch; merge the base"
        " into it."
    ),
    "base_unverified": "GitHub did not verify the signature of the hub's merge of the base; the hub does not merge it.",
    "base_refused": "GitHub refused to merge the base into this pull request.",
    "base_unknown": (
        "The hub could not read within 30 minutes whether the base changed the same files; merge the base into the pull"
        " request."
    ),
    "base_occupied": (
        "A session or a conflict order worked on the branch for 30 minutes, so the hub did not merge the base into it;"
        " the merge waits for a new push."
    ),
    "base_unsent": (
        "The hub's merge of the base did not reach GitHub within 30 minutes and changed nothing; merge the base into"
        " the pull request."
    ),
    "base_lost": (
        "The hub ordered the merge of the base into this pull request, but no new head came within 30 minutes; merge"
        " the base into the pull request."
    ),
    "read_failed": (
        "One or more earlier reads from GitHub whether the pull request merged failed; the last one may have found no"
        " merge."
    ),
    "unclear": "GitHub gave no clear answer to the merge; one request waits and tries again at most three times.",
    "act_not_connected": "The person has no own GitHub account connected; connect it, then approve again.",
    "act_no_access": "GitHub gives the person's account no right to merge here.",
    "act_refused": "GitHub refused the merge of the person's account.",
    "act_stale": "The pull request moved before the merge; approve the new release.",
    "act_invalid": "The device could not verify the release approval; approve this release again.",
    "act_unclear": "GitHub did not answer the merge, and it did not merge; approve this release again.",
    "act_unanswered": "No device carried out the merge in time; approve this release again.",
    "act_unconfirmed": "The merge was reported as done, but the hub never saw it at GitHub.",
}
"""One sentence for a person per reason of the executor and of the workgroup's criteria (ADR-1660 section 4); the rules
of the assessment take theirs from `agent_hub.mergepolicy.assess.SOURCES`."""
PASSING_ENDS = frozenset({"unclear", "read_failed"})
"""The ends `failed` of an executor's request that say only that GitHub did not answer (`executor.UNCLEAR`,
`executor.READ_FAILED`): they say nothing about the head, so auto-merge counts neither against it
(`agent_hub.automerge.store._executed`)."""
BLOCKER_TEXTS: dict[str, str] = {
    **{code: source[2] for code, source in merge_assess.SOURCES.items()},
    **REASON_TEXTS,
}
"""Every code's sentence, built once when the module loads (no work per row a route answers)."""
UNKNOWN_TEXT = "See the hub's reason code."
_LINES = {code: {"code": code, "text": text} for code, text in BLOCKER_TEXTS.items()}
"""The answered line of every known code, built once as well: a list of 100 refused requests names up to 2,000."""


def blocker_lines(codes: object) -> list[dict[str, str]] | None:
    """`blockers` as the routes answer it: per code `{code, text}`, one line per blocker; None without blockers."""
    if not isinstance(codes, (list, tuple)) or not codes:
        return None
    return [_LINES.get(code) or {"code": str(code), "text": _text(str(code))} for code in codes]


def _text(code: str) -> str:
    """The sentence of one code; a rule of the base the hub does not know (`release_hold.RULE`) is named."""
    if code.startswith(release_hold.RULE):
        kind = code.removeprefix(release_hold.RULE)
        return f"The base has a protection rule the hub does not know ({kind}); it does not merge past it."
    return BLOCKER_TEXTS.get(code, UNKNOWN_TEXT)


_LIST = (
    f"(SELECT {COLUMNS} FROM hub.merge_request WHERE wg_id = %(wg)s AND state IN ('queued', 'running')"
    " ORDER BY created_at DESC, id DESC LIMIT %(live)s)"
    f" UNION ALL (SELECT {COLUMNS} FROM hub.merge_request WHERE wg_id = %(wg)s"
    " AND state IN ('merged', 'refused', 'cancelled', 'failed') ORDER BY created_at DESC, id DESC LIMIT %(ended)s)"
    " ORDER BY created_at DESC, id DESC"
)
STATES = ("live", "ended")
"""The values of `state`: the queued and running requests, and those that ended."""
KIND = pages.Kind(
    "hub.merge_request",
    COLUMNS,
    "wg_id = %(scope)s",
    "created_at",
    "state IN ('queued', 'running')",
    "state IN ('merged', 'refused', 'cancelled', 'failed')",
)
_ONLY_PULL = (
    " AND org_id = (SELECT w.org_id FROM hub.wg w WHERE w.id = %(scope)s) AND repo = %(repo)s AND number = %(number)s"
)
"""Only the requests of one pull request (`ONE_PULL`)."""
ONE_PULL = replace(KIND, scope="(wg_id = %(scope)s) IS TRUE", few=True)
"""The list of one pull request, by the index `merge_request_newest`; its live one, at most one, by
`merge_request_live`. `IS TRUE` keeps the workgroup out of every index: with it, and without statistics, the planner
walks the requests of the whole workgroup to find those of the pull request."""
_ONE = f"SELECT {COLUMNS} FROM hub.merge_request WHERE id = %s AND wg_id = %s"
"""One request of a workgroup; `cancel` reads it, then locks it `FOR UPDATE` (a module constant, so the row-lock scan of
`tests/platform/hub/contexts/test_row_locks.py` sees the table it locks)."""
PULL = (
    "SELECT p.state, p.base, p.head_sha, EXISTS (SELECT 1 FROM hub.core_pull_task ct"
    " JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = r.id AND ct.number = p.number AND t.wg_id = %(wg)s)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The hub reader's facts of a pull request of the organization's repository (ADR-1137): state, base, head and whether
a task of the workgroup is linked to it; no row for a repository of another organization, one the hub reads only for
the overview (`coordinated` false, ADR-1516 section 2) or an unknown number."""
OWNER_PULL = (
    "SELECT p.state, p.base, p.head_sha,"
    " EXISTS (SELECT 1 FROM hub.org o WHERE o.id = r.org_id AND o.default_wg = %(wg)s)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""`PULL` of a request of origin `OWNER`: the organization's default workgroup is the request's, by the primary key of
`hub.org`, in place of a linked task."""
OUTSIDE_PULL = (
    "SELECT p.state, CASE WHEN p.facts ->> 'base_ref' = p.merge_base THEN p.merge_base ELSE '' END, p.head_sha,"
    " p.wg_id = %(wg)s FROM hub.pull_record_pull p"
    " WHERE p.org_id = %(org)s AND p.repo = %(repo)s AND p.number = %(number)s AND p.merge_base IS NOT NULL"
)
"""`PULL` of a pull request outside the core repositories (origin `OUTSIDE`): the state the hub's own read keeps, the
base of its last build of the facts (`agent_hub.records.outside_merge`) while the hub's newest read names the same base
(`facts.base_ref`), else no base (empty, which differs from every request's base: a pull request retargeted after its
build is refused `base_mismatch`, the review findings of #2558), the head and whether the row's workgroup is the
request's (`pull_record_pull_key`). `pull` reads it only for a repository the organization does not list, decided as
every module of the records outside the core decides it (`agent_hub.records.outside.listed`, `core_repo_listed_name`):
a listed coordinated repository is `PULL`'s, and one listed for the overview only (`coordinated` false, ADR-1516
section 2) is neither's, as the read, the Ready, the light checks and the build outside the core leave it out too."""


@dataclass(frozen=True)
class Pull:
    """The hub reader's facts of a pull request (`PULL`)."""

    state: str
    base: str
    head_sha: str
    linked: bool


def pull(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    outside: bool = False,
    owner: bool = False,
) -> Pull | None:
    """The facts of `repo#number` as the hub's reader keeps them (`OUTSIDE_PULL` for a request of origin `OUTSIDE`,
    `OWNER_PULL` for one of origin `OWNER`); None when the organization has no such pull request. A request of origin
    `OUTSIDE` has none once the organization lists the repository, coordinated or for the overview (`OUTSIDE_PULL`), so
    `PULL` and `OUTSIDE_PULL` never both answer for one repository."""
    if outside and outside_records.listed(connection, org, repo) is not None:
        return None
    statement = OUTSIDE_PULL if outside else OWNER_PULL if owner else PULL
    row = connection.execute(statement, {"org": org, "wg": wg, "repo": repo, "number": number}).fetchone()
    return None if row is None else Pull(str(row[0]), str(row[1]), str(row[2]), bool(row[3]))


def view(row: tuple[Any, ...]) -> dict[str, Any]:
    """The answer form of one request (`api/objects.json#/$defs/merge_request`)."""
    (
        ident,
        _org,
        _wg,
        repo,
        number,
        base,
        head,
        actor_kind,
        actor,
        origin,
        grant,
        order,
        version,
        key,
        state,
        reason,
        cancel,
        attempts,
        _lease,
        merge_sha,
        created,
        updated,
        ended,
        _claim,
        _enqueued,
        _looked,
        blockers,
    ) = row
    return {
        "id": str(ident),
        "repo": repo,
        "number": number,
        "base": base,
        "head_sha": head,
        "actor_kind": actor_kind,
        "actor_id": None if actor is None else str(actor),
        "origin": origin,
        "grant_id": None if grant is None else str(grant),
        "order_id": None if order is None else str(order),
        "policy_version": version,
        "idempotency_key": key,
        "state": state,
        "reason": reason,
        "cancel_requested": bool(cancel),
        "attempts": attempts,
        "merge_sha": merge_sha,
        "created_at": format_time(created),
        "updated_at": format_time(updated),
        "ended_at": None if ended is None else format_time(ended),
        "blockers": blocker_lines(blockers),
    }


def audit(
    connection: Connection,
    row: tuple[Any, ...],
    event: str,
    *,
    now: datetime,
    actor: UUID | None,
    result: str = "ok",
    said: Mapping[str, int | str] | None = None,
) -> None:
    """One `pr.merge_request` row: the request, its origin, its state after `event`, the reason and the attempt, and
    after a refusal of GitHub its HTTP status and the class of its reason (`said`: `github_status`, `github_cause`,
    `merging.executor.said`), never its text. No repository or branch name (02-data-model.md section 2.9): the request's
    record names them. Kept for one append of all of a pr-watch report's rows inside `audit.chain.held`
    (`agent_hub.contexts.watch.report`, whose hand-overs and stops come here), appended at once everywhere else
    (`audit.chain.hold`)."""
    found = view(row)
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub" if actor is None else "user",
            actor_id=actor,
            action=AUDIT,
            result=result,
            org_id=cast(UUID, row[1]),
            wg_id=cast(UUID, row[2]),
            target_kind="merge_request",
            target_id=found["id"],
            detail={
                "event": event,
                "origin": found["origin"],
                "state": found["state"],
                "reason": found["reason"],
                "attempts": found["attempts"],
                **(said or {}),
            },
        ),
    )


def only_pull(repo: str, number: int) -> tuple[str, dict[str, Any]]:
    """The condition of `pages.Asked.only` for the requests of one pull request, and its parameters."""
    return _ONLY_PULL, {"repo": repo.lower(), "number": number}


def list_requests(connection: Connection, user: UUID, wg: UUID, page: pages.Asked | None = None) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/merge-requests` (`wg:read`): the newest `LIVE_SHOWN` live requests and the newest
    `ENDED_SHOWN` ended ones, newest first; `cut` when either list left older ones out. With `page` one page of the
    requests it asks for (`pages`)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    if page is not None:
        found, extra = pages.read(connection, ONE_PULL if page.only else KIND, wg, page)
        return {"requests": [view(row) for row in found], **extra}
    rows = connection.execute(_LIST, {"wg": wg, "live": LIVE_SHOWN + 1, "ended": ENDED_SHOWN + 1}).fetchall()
    live = [row for row in rows if row[14] in ("queued", "running")]
    ended = [row for row in rows if row[14] not in ("queued", "running")]
    dropped = {id(found[-1]) for found, shown in ((live, LIVE_SHOWN), (ended, ENDED_SHOWN)) if len(found) > shown}
    return {"requests": [view(row) for row in rows if id(row) not in dropped], "cut": bool(dropped)}


def _same(row: tuple[Any, ...], repo: str, number: int, base: str, head: str) -> bool:
    return (row[3], row[4], row[5], row[6]) == (repo, number, base, head)


def _checked_pull(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    base: str,
    head: str,
    outside: bool = False,
    owner: bool = False,
) -> None:
    """The pull request's facts admit the request (module docstring), else the refusal."""
    found = pull(connection, org=org, wg=wg, repo=repo, number=number, outside=outside, owner=owner)
    if found is None or not found.linked:
        raise HubError("not_found")
    if found.state != "open":
        raise HubError("conflict", detail={"reason": "not_open"})
    if found.base != base:
        raise HubError("conflict", detail={"reason": "base_mismatch"})
    if found.head_sha != head:
        raise HubError("conflict", detail={"reason": "stale_head"})


@dataclass(frozen=True)
class Act:
    """The act of a person on GitHub a release's merge request stands for (`hub.person_act`, ADR-3726): the merge the
    person's own account writes, so the merge executor never claims the request; with `merged`, the merge commit, a
    merge already made on GitHub: the request is `merged` from the start. `ended` collects the requests the insert ends
    before it (`_end_proven`, `_end_refused`, `_end_stopped`), which the caller notes after its commit
    (`note_ended`)."""

    id: UUID
    merged: str | None = None
    ended: list[UUID] = field(default_factory=list, compare=False)


def _insert(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    base: str,
    head: str,
    actor: UUID | None,
    origin: str,
    grant: UUID | None,
    order: UUID | None,
    key: str,
    now: datetime,
    act: Act | None = None,
    ended: list[UUID] | None = None,
) -> tuple[Any, ...]:
    merged = None if act is None else act.merged
    release_text.refuse_unapproved(repo, base, origin)  # ADR-1821: every path into main of dfxswiss/agent but one
    values = (
        UUID(uuid7(int(now.timestamp() * 1000))),
        org,
        wg,
        repo,
        number,
        base,
        head,
        "hub" if actor is None else "user",
        actor,
        origin,
        grant,
        order,
        # the version of the hub's assessor (ADR-1688), also before the executor runs or while it is off
        policy.current().version(connection, repo, base) or merge_engine.VERSION,
        key,
        "queued" if merged is None else "merged",
        now,
        now,
        None if act is None else act.id,
        merged,
        None if merged is None else now,
    )
    # the live request first, so no settlement ends it between this decision and the insert
    live = None if act is None else connection.execute(_LIVE_LOCK, (org, repo, number)).fetchone()
    proven = None if act is None else _end_proven(connection, org, repo, number, now=now, ended=act.ended)
    if merged is not None and live is not None and live[1] == head and (proven is None or proven[0] != live[0]):
        # a live request of this head the facts do not let end now (a worker runs it): it is the one candidate for the
        # record, so the rollout waits for its end instead of writing a second one (`merge_request_live` does not hold a
        # `merged` row back) - also where an older `merged` record of the head exists, which `_MERGED_AT` would answer
        # while the live request still ends `merged` beside it (follow-up of #4614 and #4730, point 1)
        raise HubError("conflict", detail={"reason": "duplicate"})
    if proven is None and act is not None:  # a settlement that committed before the lock recorded the merge already
        proven = connection.execute(_MERGED_AT, (org, repo, number, head)).fetchone()
    if proven is not None:  # the hub's facts already prove the live request merged: exactly one record of it
        if merged is not None and proven[6] == head:
            return proven
        raise HubError("conflict", detail={"reason": "not_open"})
    # the person's next own merge never waits for the facts of one before it that GitHub refused (`_end_refused`)
    hides = None
    if act is not None:
        hides = _end_refused(connection, org, repo, number, now=now, actor=actor, ended=act.ended)
    row = connection.execute(_INSERT, values).fetchone()
    if (
        row is None
        and act is not None
        and _end_stopped(connection, org, repo, number, now=now, actor=actor, ended=act.ended)
    ):
        hides = now
        row = connection.execute(_INSERT, values).fetchone()  # the person's own merge takes the freed place
    if row is None and act is None and actor is not None:  # a person's merge never waits behind one the hub asked for
        gone = [] if ended is None else ended
        tried = _end_hub_wait(connection, org, repo, number, now=now, actor=actor, ended=gone)
        if tried is not None:
            row = connection.execute(_INSERT, values).fetchone()
        if tried and row is not None:  # the ended one may have merged: the executor reads GitHub before it writes
            row = connection.execute(_TRIED, (row[0],)).fetchone()
    if row is None:  # a live request of the organization holds the pull request (`merge_request_live`)
        raise HubError("conflict", detail={"reason": "duplicate"})
    if hides is not None and row[14] == "queued":  # it may hide the merge of the request it replaced
        row = cast(tuple[Any, ...], connection.execute(_HIDES, (hides, row[0])).fetchone())
    audit(connection, row, str(row[14]), now=now, actor=actor)
    return cast(tuple[Any, ...], row)


_INSERT = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
    " grant_id, order_id, policy_version, idempotency_key, state, created_at, updated_at, person_act, merge_sha,"
    " ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    f" ON CONFLICT DO NOTHING RETURNING {COLUMNS}"
)
SUPERSEDED = "superseded"
"""The reason of a request a cancel stopped while it waited for the hub's facts, ended for the merge of a person's own
account (`_end_stopped`), and of a queued request of the hub ended for the merge a person asked for
(`_end_hub_wait`)."""
GAVE_WAY: LiteralString = "((m.state = 'cancelled' AND m.reason = 'superseded' AND NOT m.cancel_requested) IS TRUE)"
"""The request `m` of the hub only gave way to the merge a person asked for (`SUPERSEDED`, `_end_hub_wait`): it says
nothing about its head, so the hub may ask for the same head again once that request ended without the merge. One a
person had cancelled before (`cancel_requested`, `_end_stopped`) is no such end: a person's cancel stops the head as
ever."""
_STOPPED_WAITING = (
    "m.person_act IS NULL AND m.cancel_requested AND m.enqueued_at IS NULL"
    " AND m.reason IN ('merge_unconfirmed', 'merge_unconfirmed_workflows')"
)
"""A queued request of the executor that a cancel stopped while it waits for the hub's facts (`executor.WAITING`,
`UNCONFIRMED_WAITING`)."""
_STOPPED_END = (
    f"UPDATE hub.merge_request m SET state = 'cancelled', reason = '{SUPERSEDED}', updated_at = %s, ended_at = %s"
    f" WHERE m.org_id = %s AND m.repo = %s AND m.number = %s AND m.state = 'queued' AND {_STOPPED_WAITING}"
    f" RETURNING {COLUMNS}"
)
"""End the live request of a pull request that a cancel stopped while it waits for the hub's facts
(`_STOPPED_WAITING`): the unique key `merge_request_live`, at most one row. A running one (the executor settles it
right now) and every other live request stay."""
BASE_WAITS = frozenset({"base_taking", "base_place", "base_session", "base_unread", "base_unconfirmed"})
"""The reasons a request of the hub waits with before its merge write because of its base (`merging.basetake`)."""
BASE_ENDS = frozenset(
    {
        *("base_rounds", "base_unwritable", "base_unverified", "base_refused"),
        *("base_unknown", "base_occupied", "base_unsent", "base_lost"),
    }
)
"""The reasons a request of the hub ends `refused` with because of its base (`merging.basetake`): each refuses exactly
the head (`automerge.store.HEAD_REFUSALS`)."""
_HUB_WAIT_END = (
    f"UPDATE hub.merge_request SET state = 'cancelled', reason = '{SUPERSEDED}', waits_for = NULL, updated_at = %s,"
    " ended_at = %s WHERE org_id = %s AND repo = %s AND number = %s AND state = 'queued' AND actor_id IS NULL"
    " AND enqueued_at IS NULL AND COALESCE(reason, '') NOT IN ('merge_unconfirmed', 'merge_unconfirmed_workflows')"
    f" RETURNING {COLUMNS}"
)
"""End the queued request the hub itself asked for (`_end_hub_wait`): not a running one, one in the merge queue of
GitHub, or one after a refusal that may hide a merge. The unique key `merge_request_live`, at most one row."""
_TRIED = f"UPDATE hub.merge_request SET attempts = 1 WHERE id = %s RETURNING {COLUMNS}"
"""The person's request in place of one with an attempt: `executor._retried` first reads whether GitHub merged the head;
the primary key."""
_WROTE_NOTHING = ", ".join(f"'{outcome}'" for outcome in sorted(WROTE_NOTHING))
_PERSON_WAITING = (
    f"m.unconfirmed_at IS NOT NULL AND (a.outcome IN ({_WROTE_NOTHING})"
    " OR (m.cancel_requested AND a.written_at IS NULL))"
)
"""A person's request that carries the uncertainty of the request it replaced (`unconfirmed_at`) and only waits for the
hub's facts: GitHub refused its write, or a cancel marked it before any write (`cancel`, `_WRITTEN`; Review 2 of #4445
at 3f45d4e5, finding 3)."""
_REFUSED_WAITING = (
    f"SELECT m.id, a.outcome IN ({_WROTE_NOTHING}) AND NOT (m.cancel_requested AND a.written_at IS NULL), a.outcome,"
    " m.unconfirmed_at FROM hub.merge_request m"
    " JOIN hub.person_act a ON a.id = m.person_act"
    " WHERE m.org_id = %s AND m.repo = %s AND m.number = %s AND m.state = 'queued'"
    f" AND {_PERSON_WAITING} FOR UPDATE OF m"
)
"""The person's request of a pull request that only waits for the hub's facts (`_PERSON_WAITING`,
`agent_hub.personacts.settle`), and whether it ends `refused`: GitHub refused its write, unless a cancel marked it
before any write - an outcome the executor reported after that cancel (`act_stale`, ...) wrote nothing either, so the
request ends `cancelled` with `superseded` as the table says (Review 2 of #4452, finding 5). The unique key
`merge_request_live` and the primary key of the act, at most one row."""
_GIVES_WAY = (
    "SELECT 1 FROM hub.merge_request m LEFT JOIN hub.person_act a ON a.id = m.person_act WHERE m.id = %s"
    f" AND m.state = 'queued' AND (({_STOPPED_WAITING}) OR (m.person_act IS NOT NULL AND {_PERSON_WAITING}))"
)
"""Whether one request, by its primary key, would make room for a person's own merge of its pull request: the
executor's request a cancel stopped (`_STOPPED_WAITING`, `_end_stopped`) or a person's that only waits for the facts
(`_PERSON_WAITING`, `_end_refused`) - `gives_way`."""
_REFUSED_NOW = (
    "UPDATE hub.merge_request SET state = 'refused', reason = %s, blockers = ARRAY[%s::text], updated_at = %s,"
    f" ended_at = %s WHERE id = %s RETURNING {COLUMNS}"
)
_SUPERSEDED_NOW = (
    f"UPDATE hub.merge_request SET state = 'cancelled', reason = '{SUPERSEDED}', updated_at = %s, ended_at = %s"
    f" WHERE id = %s RETURNING {COLUMNS}"
)
"""End a person's request a cancel marked before its write for the person's next own merge (`_end_refused`): the
primary key."""
_PROVEN_WAITING = (
    "SELECT m.id, g.merge_sha FROM hub.merge_request m"
    " JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number AND p.state = 'merged'"
    " AND p.head_sha = m.head_sha"
    " JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = m.number AND g.merged"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.head_sha = m.head_sha AND g.merge_sha IS NOT NULL"
    " WHERE m.org_id = %s AND m.repo = %s AND m.number = %s AND m.state = 'queued' FOR UPDATE OF m"
)
"""The queued request of a pull request, in whatever state of the table it waits, where the hub's facts already prove
its merge: the reader keeps the pull request merged at exactly its pinned head and the mirror names the merge commit
for that head (`executor._MERGED_KNOWN`, `agent_hub.personacts.settle.DUE` alike). One rule for every queued request -
the executor's waiting one, stopped or not, one whose lease was taken back or that went back after another attempt, an
ordinary one, a person's whatever its act - since the proof ends each of them `merged` by the table's first row
(`executor._settle_waiting`, `_settle_tried`, `personacts.settle`); before, only the requests that give way
(`_GIVES_WAY`) were ended here, and a second text's rollout recorded a second merge beside one whose lease was taken
back (follow-up of #4452, point 1 of the second analysis). A running request is left to its worker (`_insert`). The
unique key `merge_request_live`, the unique names of `hub.core_repo`, `hub.core_pull` and `hub.gh_pull`, at most one
row."""
_PROVEN_NOW = (
    "UPDATE hub.merge_request SET state = 'merged', reason = NULL, merge_sha = %s, updated_at = %s, ended_at = %s"
    f" WHERE id = %s RETURNING {COLUMNS}"
)
_LIVE_LOCK = (
    "SELECT id, head_sha FROM hub.merge_request WHERE org_id = %s AND repo = %s AND number = %s"
    " AND state IN ('queued', 'running') FOR UPDATE"
)
"""Lock the live request of a pull request before a person's own act decides about it (`_insert`): the settlement of a
person's act (`agent_hub.personacts.settle`, `FOR UPDATE SKIP LOCKED`) skips it, and the executor's end of it
(`executor._merged`, `_fresh`) waits for this transaction. Neither takes the pull request's advisory lock
(`lock_pull`), so without this row lock a settlement could commit the merge between the reads of `_end_proven` and
the insert, and the rollout wrote a second `merged` record (follow-up of #4452, point 1). The one lock order: an
advisory lock of the pull request or its base first, then the rows of merge requests, the global audit lock last -
every writer of a merge request takes the advisory lock, if at all, before its row lock, and its audit row after
them (the release approval keeps its rows back until then, also those of the device requests its own request expires
or replaces, `agent_hub.release.approvals.approve`), so no wait closes a circle. With the request's pinned head: a live
one of the rollout's head is the one candidate for its record. The unique key `merge_request_live`, at most one row."""
_MERGED_AT = (
    f"SELECT {COLUMNS} FROM hub.merge_request WHERE org_id = %s AND repo = %s AND number = %s AND head_sha = %s"
    " AND state = 'merged' ORDER BY created_at, id LIMIT 1"
)
"""The record of the merge of a pull request at a head, read after `_LIVE_LOCK` in a statement of its own, so it sees a
settlement that committed while this transaction waited: the rollout of that merge is answered with it instead of a
second record, an order is refused `not_open`. By the partial index `merge_request_merged_head` (migration
`20261230121000_merge_request_merged_head`), so a pull request with many requests reads its merged ones of that head
alone (follow-up of #4452, point 5 of the second analysis)."""
_HIDES = f"UPDATE hub.merge_request SET unconfirmed_at = %s WHERE id = %s RETURNING {COLUMNS}"
"""Mark the person's new request as one that may hide the merge of the request it replaced: its refusal waits for the
hub's facts first (`agent_hub.personacts.settle.refusal`); the primary key."""


def _end_proven(
    connection: Connection, org: UUID, repo: str, number: int, *, now: datetime, ended: list[UUID]
) -> tuple[Any, ...] | None:
    """Settle the queued request of the pull request by the hub's facts before a person's own act takes its place
    (`_PROVEN_WAITING`, whatever it waits for): where they already prove its merge at its pinned head, it ends `merged`
    with that commit now, audited for the hub as its settlement would (`executor._settle_waiting`,
    `agent_hub.personacts.settle`), and the caller inserts no second request - the rollout of that merge is answered
    with this record, an order is refused `not_open`. Before, the renewal of a merge whose proof arrived before the
    settlement inserted a `merged` replacement, and the stopped request later ended `merged` as well: two records of one
    merge (Review 2 of #4452, finding 2). None where no queued request is proven merged. `ended`: `Act.ended`."""
    found = connection.execute(_PROVEN_WAITING, (org, repo, number)).fetchone()
    if found is None:
        return None
    row = cast(tuple[Any, ...], connection.execute(_PROVEN_NOW, (found[1], now, now, found[0])).fetchone())
    audit(connection, row, "merged", now=now, actor=None)
    ended.append(row[0])
    return row


def _end_stopped(
    connection: Connection,
    org: UUID,
    repo: str,
    number: int,
    *,
    now: datetime,
    actor: UUID | None,
    ended: list[UUID],
) -> bool:
    """Make room for the merge the person's own account writes (`Act`, ADR-3726) where a request a cancel
    stopped while it waits for the hub's facts holds the pull request: GitHub lets the person merge, so the
    platform is never stricter (Review 1 of #4445 at ef785eed). The stopped request ends `cancelled` with the
    reason `superseded` in the same transaction, audited with the person; GitHub judges the person's write. The
    person's request is marked (`_HIDES`): a merge the stopped request made whose facts arrive later shows the
    pull request merged, so GitHub refuses the person's write, and that refusal waits up to
    `agent_hub.personacts.settle.UNCLEAR` after GitHub's answer for the hub's facts: the request ends `merged` with
    that commit where they show it, else `refused` with GitHub's reason (Review 1 of #4445 at 3807646f). Whether
    it freed the place. `ended`: `Act.ended`."""
    done = connection.execute(_STOPPED_END, (now, now, org, repo, number)).fetchone()
    if done is None:
        return False
    audit(connection, cast(tuple[Any, ...], done), "cancelled", now=now, actor=actor, result="denied")
    ended.append(done[0])
    return True


def _end_hub_wait(
    connection: Connection, org: UUID, repo: str, number: int, *, now: datetime, actor: UUID, ended: list[UUID]
) -> int | None:
    """Make room for a person's own request where a request of the hub waits in the queue, whatever it waits for
    (ADR-1660 section 4): the hub's wait never holds a person's merge. The hub's request ends `cancelled` with the
    reason `superseded`, audited with the person. The attempts it had, None where it freed no place. `ended` collects
    it for the caller's note after the commit (`note_ended`)."""
    done = connection.execute(_HUB_WAIT_END, (now, now, org, repo, number)).fetchone()
    if done is None:
        return None
    audit(connection, cast(tuple[Any, ...], done), "cancelled", now=now, actor=actor, result="denied")
    ended.append(done[0])
    return int(done[17])


def _end_refused(
    connection: Connection,
    org: UUID,
    repo: str,
    number: int,
    *,
    now: datetime,
    actor: UUID | None,
    ended: list[UUID],
) -> datetime | None:
    """End the person's request that only waits for the hub's facts (`_REFUSED_WAITING`) before the person's next own
    merge of the pull request: after GitHub's refusal `refused` with GitHub's reason now, after a cancel before its
    write `cancelled` with the reason `superseded` (Review 2 of #4445 at 3f45d4e5), audited with the person, so the
    platform never holds that merge back where GitHub lets it through. The new request carries the mark on
    (`unconfirmed_at`, returned), so its own refusal waits for the same facts and a late merge still ends a request
    `merged`; None where no such request holds the pull request. `ended`: `Act.ended`."""
    found = connection.execute(_REFUSED_WAITING, (org, repo, number)).fetchone()
    if found is None:
        return None
    ident, refused, outcome, hides = found
    if refused:
        done = connection.execute(_REFUSED_NOW, (outcome, outcome, now, now, ident)).fetchone()
        audit(connection, cast(tuple[Any, ...], done), "refused", now=now, actor=actor, result="denied")
    else:
        done = connection.execute(_SUPERSEDED_NOW, (now, now, ident)).fetchone()
        audit(connection, cast(tuple[Any, ...], done), "cancelled", now=now, actor=actor, result="denied")
    ended.append(ident)
    return cast(datetime, hides)


def gives_way(connection: Connection, merge_request: UUID) -> bool:
    """The merge request makes room for the person's own merge of its pull request (`_GIVES_WAY`): the executor's
    request a cancel stopped while it waits for the hub's facts, or the person's request that only waits for them after
    GitHub's refusal or a cancel before its write. The person's next own act on the release may order again, also with
    the key that approved the text before (`agent_hub.release.approvals._renews`; Review 2 of #4445 at 3f45d4e5,
    finding 4), and its insert ends this request first (`_end_stopped`, `_end_refused`)."""
    return connection.execute(_GIVES_WAY, (merge_request,)).fetchone() is not None


def _lock(connection: Connection, org: UUID, repo: str, number: int) -> None:
    """Serialize the requests of one pull request of an organization, so the checks and the insert see each other."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (f"{org}:{repo}#{number}",)
    )


lock_pull = _lock
"""The same lock for the release approvals of ADR-1821 (`agent_hub.release.approvals`), whose completing approval
inserts the merge request of the pull request."""


def insert_release(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    base: str,
    head: str,
    actor: UUID,
    grant: UUID | None,
    key: str,
    now: datetime,
    act: Act | None = None,
) -> tuple[Any, ...]:
    """The one merge request the release approval orders (ADR-1821 section 5, origin `release`): the approving
    person under their release grant, pinned like a person's request; the caller holds `lock_pull` and checked the
    pull request, the release's facts and the freeze. With `act` the person's own act on GitHub, which needs no grant
    (ADR-3726). A live request of the pull request refuses (`duplicate`) - with `act` but one a cancel stopped while
    it waits for the hub's facts, which ends `cancelled` with the reason `superseded` instead (`_end_stopped`), and
    the person's own one GitHub refused that only waits for those facts, which ends `refused` (`_end_refused`). Where
    those facts already prove the waiting request's merge, it ends `merged` first and no second request is inserted:
    the rollout of that merge gets that record, an order is refused `not_open` (`_end_proven`). The live request is
    locked first (`_LIVE_LOCK`), and a merge a settlement recorded before that lock is the rollout's record as well
    (`_MERGED_AT`), so the settlement and the rollout never record one merge twice, in whatever order they run."""
    return _insert(
        connection,
        org=org,
        wg=wg,
        repo=repo,
        number=number,
        base=base,
        head=head,
        actor=actor,
        origin=release_text.ORIGIN,
        grant=grant,
        order=None,
        key=key,
        now=now,
        act=act,
    )


def create(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    base: str,
    head_sha: str,
    key: str,
    now: datetime,
    session: bool = False,
    ended: list[UUID] | None = None,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-requests` (`wg:write` or an active admin of the organization, `grants.may_ask`;
    module docstring): the person's request, also when the person's local agent or hosted orchestrator sends it; an
    agent acting as a session asks through `github.merge` instead (`for_task`) and is refused here
    (`mode_needs_instruction`). `ended` collects the request of the hub that gave way (`_end_hub_wait`), which the
    caller notes after its commit (`note_ended`)."""
    grants.require_ask(connection, wg, user)
    if session:
        raise HubError("mode_needs_instruction")
    return _request(
        connection, user, wg, repo=repo, number=number, base=base, head_sha=head_sha, key=key, now=now, ended=ended
    )


TASK_REASONS = frozenset({"not_open", "base_mismatch", "stale_head", "frozen", "duplicate", "idempotency_mismatch"})
"""The reasons of a refused request (`conflict`) that the session's operation names (`for_task`)."""
OWNING_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts", "asked")
"""The roles by which a task works on a pull request: `agent_hub.contexts.watch.WORKING_ROLES`, kept here to import no
module of the contexts (`tests/platform/hub/merging/test_session_merge.py` keeps both equal)."""
_OWNING = ", ".join(f"'{role}'" for role in OWNING_ROLES)
OWN = (
    "SELECT p.base FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = r.id AND ct.number = p.number"
    f" AND ct.task_id = %(task)s AND (ct.source = 'title' OR ct.role IN ({_OWNING})))"
)
"""The base of a pull request that is the session's task's own (`for_task`); no row otherwise. Only a link by which
the task works on the pull request counts - its title, or a row in a working role (`OWNING_ROLES`: created, adopted,
pushed, rebased, resolved its conflicts, or a person asked the task to work on it),
the rule by which `agent_hub.pulls.tasks` finds the responsible task; a `read`, `commented`, `reviewed`, `updated` or
`merged` row alone, which a session writes when it only reads or comments on another task's pull request, never makes
it the task's own (Review 2 of 1dc41ba)."""
NEWEST_ROWS = 50
"""The newest involvement rows of a link `NEWEST_PULL` looks at for one with a task link."""
_NEWEST_FROM = (
    " FROM (SELECT {alias}i.id, {alias}i.at FROM hub.pr_involvement {alias}i"
    " WHERE {alias}i.wg_id = {wg} AND {alias}i.epoch = {epoch} AND {alias}i.tag = {tag}"
    f" ORDER BY {{alias}}i.at DESC, {{alias}}i.id DESC LIMIT {NEWEST_ROWS}) {{alias}}newest"
    " JOIN hub.core_pull_task {alias}ct ON {alias}ct.id = {alias}newest.id"
    " ORDER BY {alias}newest.at DESC, {alias}newest.id DESC LIMIT 1"
)
NEWEST_PULL = "SELECT {alias}ct.repo_id::text || ':' || {alias}ct.number" + _NEWEST_FROM
"""The core pull request of a link as `<repo_id>:<number>`: that of its newest involvement row with a task link, as the
decision ties a link to its pull request (`agent_hub.automerge.hubfacts.kept_many`, `agent_hub.automerge.reads`) - a
person's `asked` row (`pr fix-conflicts`) or a row of a device with an older core list has none, so the newest row alone
would lose an opt-out (Review 2 of #2085 at 561cbb31). It looks at the link's `NEWEST_ROWS` newest rows only, one
probe of `pr_involvement_pull` and at most `NEWEST_ROWS` of the primary key of `hub.core_pull_task`, whatever the number
of the link's rows (Review 2 of #2085 at 2791950c: walking every row cost one probe per row); a link with no task link
among them (a repository the hub does not keep as core, another organization) neither holds nor is held. `{alias}`
prefixes the aliases, `{wg}`, `{epoch}` and `{tag}` name the link."""
NEWEST_ROW = "SELECT {alias}ct.repo_id, {alias}ct.number" + _NEWEST_FROM
"""`NEWEST_PULL` as the row `(repo_id, number)`, for a probe of the pull request (`off_at`). The database keeps the same
on a link's setting row (`hub.pr_link_auto_merge.repo_id`, `number`; `hub.pr_link_auto_merge_pull()` of migration
`20261222193551_pr_link_auto_merge_pull`, which repeats this statement)."""


def settings_of(repo: str, number: str) -> str:
    """The setting rows (`wg_id`, `epoch`, `tag`, `setting`, `conditions`) of every link of the core pull request `repo`
    `number` (SQL expressions), as a row source that needs an alias: those that keep it as their link's (`NEWEST_ROW`,
    kept on the row by the database), and those that keep none while the link's watch row names it and the link's task
    worked on it - the second half of `TIE`, so a link known by its watch row alone counts for its pull request here as
    it does in what it shows (follow-up of #5191). The watch row is read and not kept on the setting row: whichever of
    the two is written first, the next statement sees both. One range of `pr_link_auto_merge_off` or
    `pr_link_auto_merge_by_pull` and one of `pr_link_watch_pull`, then only unique keys and `core_pull_task_pull`."""
    return (
        "(SELECT sk.wg_id, sk.epoch, sk.tag, sk.setting, sk.conditions FROM hub.pr_link_auto_merge sk"
        f" WHERE sk.repo_id = {repo} AND sk.number = {number}"
        " UNION ALL SELECT sn.wg_id, sn.epoch, sn.tag, sn.setting, sn.conditions FROM hub.pr_link_watch sw"
        " JOIN hub.pr_link_auto_merge sn ON sn.wg_id = sw.wg_id AND sn.epoch = sw.epoch AND sn.tag = sw.tag"
        " AND sn.repo_id IS NULL"
        " JOIN hub.pr_link sl ON sl.wg_id = sw.wg_id AND sl.epoch = sw.epoch AND sl.tag = sw.tag"
        f" WHERE sw.repo_id = {repo} AND sw.number = {number} AND EXISTS (SELECT 1 FROM hub.core_pull_task se"
        " WHERE se.repo_id = sw.repo_id AND se.number = sw.number AND se.task_id = sl.task_id))"
    )


def off_at(alias: str, repo: str, number: str, *, watched: bool = True) -> str:
    """Whether a link set `off` and not `merged` holds the core pull request `repo` `number` (SQL expressions): a
    setting row `off` of one of its links (`settings_of`), found by the pull request - never the set of every link held
    `off` in the hub nor every involvement row of the pull request (Review 2 of #2085 at 982bf3ce). A merged pull
    request is final and holds nothing any more, while a link's `closed` may be stale - a pull request closed and
    reopened keeps it until the device reads it again, or for ever without a device (Review 1 of #2085 at e06df2f9) - so
    it still holds. A row keeps its pull request when newer involvement rows without a task link push the task link out
    of `NEWEST_ROWS`: the `off` holds on. A link the hub's records tie to no pull request and that is named as this one
    holds it too (`_NAMED_OFF`, one range of `pr_link_pull_number`); a watch row of a pull request the link's task never
    worked on is the device's word alone and no tie (`held.TIE`). `alias` prefixes the aliases; without `watched` only
    the rows that keep the pull request count, one probe of `pr_link_auto_merge_off`."""
    a = alias
    rows = settings_of(repo, number) if watched else "hub.pr_link_auto_merge"
    kept = "" if watched else f"{a}s.repo_id = {repo} AND {a}s.number = {number} AND "
    tied = (
        f"EXISTS (SELECT 1 FROM {rows} {a}s JOIN hub.pr_link {a}l ON {a}l.wg_id = {a}s.wg_id"
        f" AND {a}l.epoch = {a}s.epoch AND {a}l.tag = {a}s.tag AND {a}l.outcome IS DISTINCT FROM 'merged'"
        f" WHERE {kept}{a}s.setting = 'off')"
    )
    if not watched:
        return tied
    return (
        f"({tied} OR EXISTS (SELECT 1 FROM (SELECT {a}c.org_id, {a}c.full_name AS repo, {number} AS number"
        f" FROM hub.core_repo {a}c WHERE {a}c.id = {repo}) p WHERE {_NAMED_OFF}))"
    )


def tie_allows(setting: str, pull: str) -> str:
    """Whether the link of the setting row aliased `setting` may be the pull request its name says (`pull`, an alias
    with `org_id`, `repo` and `number`): the hub's records tie it to no core pull request, or to exactly this one, as
    after the organization took the repository off its list. The tie is that of `held.TIE`: the pull request the row
    keeps (`hub.pr_link_auto_merge.repo_id`), else the one its watch row names and its task worked on. It comes from
    what the link's task did there, while a name may be given by hand, so a link tied to another pull request is that
    one's whatever its name says (`off_at` finds it there). Only unique keys and, for a link with a watch row of a core
    pull request, one probe of `core_pull_task_pull`."""
    s = setting

    def this(row: str) -> str:
        return (
            f"({row}.number = {pull}.number AND EXISTS (SELECT 1 FROM hub.core_repo {s}r WHERE {s}r.id = {row}.repo_id"
            f" AND {s}r.org_id = {pull}.org_id AND {s}r.full_name = {pull}.repo))"
        )

    return (
        f"CASE WHEN {s}.repo_id IS NOT NULL THEN {this(s)} ELSE NOT EXISTS (SELECT 1 FROM hub.pr_link_watch {s}w"
        f" JOIN hub.pr_link {s}l ON {s}l.wg_id = {s}w.wg_id AND {s}l.epoch = {s}w.epoch AND {s}l.tag = {s}w.tag"
        f" WHERE {s}w.wg_id = {s}.wg_id AND {s}w.epoch = {s}.epoch AND {s}w.tag = {s}.tag AND NOT {this(f'{s}w')}"
        f" AND EXISTS (SELECT 1 FROM hub.core_pull_task {s}e WHERE {s}e.repo_id = {s}w.repo_id"
        f" AND {s}e.number = {s}w.number AND {s}e.task_id = {s}l.task_id)) END"
    )


_OFF_LINK = (
    " JOIN hub.pr_link_auto_merge fs ON fs.wg_id = {key}.wg_id AND fs.epoch = {key}.epoch AND fs.tag = {key}.tag"
    " AND fs.setting = 'off'"
)
_NO_NAME = (
    "NOT EXISTS (SELECT 1 FROM hub.pr_link_pull fx WHERE fx.wg_id = fl.wg_id AND fx.epoch = fl.epoch"
    " AND fx.tag = fl.tag)"
)
_UNKNOWN_PULL = (
    _NO_NAME + " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_watch fw JOIN hub.core_pull_task fe"
    " ON fe.repo_id = fw.repo_id AND fe.number = fw.number AND fe.task_id = fl.task_id"
    " WHERE fw.wg_id = fl.wg_id AND fw.epoch = fl.epoch AND fw.tag = fl.tag)"
)
"""Nothing says which pull request the link `fl` is, whose setting row keeps none: it has no name and no tie by its
watch row (`held.TIE`). One with such a tie is that pull request's alone, found there as one of `TIED_LINKS`."""
_UNKEPT_OFF = _OFF_LINK.format(key="fl") + " AND fs.repo_id IS NULL WHERE fl.outcome IS DISTINCT FROM 'merged' AND "
_UNNAMED_OFF = _UNKEPT_OFF + _UNKNOWN_PULL
"""The link `fl` is set `off`, not `merged`, and nothing says which pull request it is: no name, no task link and no tie
by its watch row."""
_TIED_ITSELF_OFF = (
    " JOIN hub.pr_link fl ON fl.wg_id = fm.wg_id AND fl.epoch = fm.epoch AND fl.tag = fm.tag" + _UNKEPT_OFF + "true"
)
"""The tied link `fm` itself is set `off` and not `merged`, whatever its name says: the tie goes before the name
(`tie_allows`)."""
_NAMED = (
    "hub.pr_link_pull fn JOIN hub.pr_link fm ON fm.wg_id = fn.wg_id AND fm.epoch = fn.epoch AND fm.tag = fn.tag"
    " AND fn.repo = p.repo AND fn.number = p.number AND fn.org_id = p.org_id"
)
"""The links `fm` named as the pull request `p`: one range of `pr_link_pull_number`."""
_ROOT = "coalesce({a}.same_epoch, {a}.epoch), coalesce({a}.same_tag, {a}.tag)"
"""The root of the group marked same a link `{a}` belongs to, itself without a mark (`pr_link_root`)."""
_NAMED_OFF = (
    "EXISTS (SELECT 1 FROM hub.pr_link_pull fn"
    + _OFF_LINK.format(key="fn")
    + " JOIN hub.pr_link fl ON fl.wg_id = fn.wg_id AND fl.epoch = fn.epoch AND fl.tag = fn.tag"
    " AND fl.outcome IS DISTINCT FROM 'merged'"
    " WHERE fn.repo = p.repo AND fn.number = p.number AND fn.org_id = p.org_id AND " + tie_allows("fs", "p") + ")"
)
"""A link named as the pull request `p` is set `off`."""
_TIED_OFF = (
    "EXISTS (SELECT 1 FROM hub.core_repo tr WHERE tr.org_id = p.org_id AND tr.full_name = p.repo AND "
    + off_at("t", "tr.id", "p.number", watched=False)
    + ")"
)
"""A link tied to exactly the pull request `p` from when the organization listed the repository is set `off`, with or
without a name: what `PULL_OFF` asks of the core pull request of that name right before the executor's write. A link
tied by its watch row alone is left to `TIED_LINKS` (`_MARKED_OFF`), which finds it by its tie as well: the second
search here, asked of every held row, only makes a pass over many of them dear."""
_TIE_OF = NEWEST_ROW.format(alias="t", wg="g.wg_id", epoch="g.epoch", tag="g.tag")
"""`{newest}` of the ties of `agent_hub.pulls.held`."""
TIE = held.TIE.format().replace("{newest}", _TIE_OF)
"""The pull request `(repo_id, number)` the link `g` is tied to (`held.TIE`)."""
TIED_LINKS = held.TIED_LINKS.replace("{{newest}}", _TIE_OF)
"""The links tied to the pull request `{pull}`, with or without a name (`held.TIED_LINKS`)."""
_GROUPS_OF = (
    f"(SELECT DISTINCT fm.wg_id, {_ROOT.format(a='fm')} FROM {{links}}) fr(wg_id, root_epoch, root_tag)"
    f" JOIN hub.pr_link fl ON fl.wg_id = fr.wg_id AND ({_ROOT.format(a='fl')}) = (fr.root_epoch, fr.root_tag)"
)
"""The links `fl` of the groups of the links `fm` of `{links}`, each group read once: many links of one group (every
link of a pull request of 200 links has its name after `agent_hub.pulls.linked.spread`) are one group here and not one
read of the group each - joined link by link, the 200 links named as a pull request met the 200 links of their group
40,000 times for every link asked, 4.5 to 5.0 s for the 200 links of one call
(`tests/platform/hub/automerge/test_links_one_group_timing.py`)."""
_TIED = (
    "WITH ft AS MATERIALIZED (SELECT tl.wg_id, tl.epoch, tl.tag, tl.same_epoch, tl.same_tag FROM "
    + TIED_LINKS.format(pull="p")
    + " tl)"
)
"""The links `ft` tied to the pull request `p`, their ties read once for both questions of `_MARKED_OFF`."""
_MARKED_OFF = (
    f"(EXISTS (SELECT 1 FROM {_GROUPS_OF.format(links=_NAMED)}{_UNNAMED_OFF})"
    f" OR EXISTS ({_TIED} SELECT 1 FROM ft fm{_TIED_ITSELF_OFF}"
    f" UNION ALL SELECT 1 FROM {_GROUPS_OF.format(links='ft fm')}{_UNNAMED_OFF}))"
)
"""An unnamed link marked same as one named as the pull request `p`, or as one tied to it, or the tied one itself by its
watch row alone, whatever its name says, is set `off`."""
LINKS_OFF = f"({_NAMED_OFF} OR ({outside_records.UNLISTED_PULL} AND ({_TIED_OFF} OR {_MARKED_OFF})))"
"""The part of `OUTSIDE_OFF` that rests on names, ties and marks alone: what every link of the pull request `p`
(`org_id`, `repo`, `number`) shows as its setting (`agent_hub.automerge.store.PULL_OFF`)."""
_WORKED = (
    "(SELECT p.task_id UNION SELECT fm.task_id FROM "
    + _NAMED
    + " UNION SELECT fi.task_id FROM "
    + _NAMED
    + " JOIN hub.pr_involvement fi ON fi.wg_id = fm.wg_id AND fi.epoch = fm.epoch AND fi.tag = fm.tag"
    f" AND fi.role IN ({_OWNING})"
    " UNION " + outside_records.RECORDED_BY + ") ft(task_id)"
)
"""The tasks `ft` that worked on the row `p`: its own, a named link's, one in a working role under a named link, one
that gave a record of it."""


def _outside_off(marked: str, worked: str) -> str:
    """An `off` of a link named as `p`, or, only while the organization does not list the repository (a core pull
    request has its own rows), one of a link tied to it, of an unnamed link marked same as a named or a tied one or of a
    task that worked on it."""
    return f"({_NAMED_OFF} OR ({outside_records.UNLISTED_PULL} AND ({_TIED_OFF} OR {marked} OR {worked})))"


OUTSIDE_OFF = _outside_off(
    _MARKED_OFF, f"EXISTS (SELECT 1 FROM {_WORKED} JOIN hub.pr_link fl ON fl.task_id = ft.task_id{_UNNAMED_OFF})"
)
"""Whether a link of the pull request `p` outside the core repositories (its row of `hub.pull_record_pull`) is set `off`
and not `merged`: of every session, task and workgroup, under every key epoch. The setting row of such a link keeps no
pull request (`hub.pr_link_auto_merge.repo_id` is null without a core task link), so the links are found by their names
(`hub.pr_link_pull`, `agent_hub.pulls.linked`), unless a link is tied to another core pull request (`tie_allows`); one
tied to this very pull request, from when the organization listed the repository, is found by its tie, whatever its name
says (`_TIED_OFF`, by its watch row alone `_MARKED_OFF`). A link without a name may be this pull request's as well - one
made before its device named pull requests, or under an older key epoch -, so an `off` of it holds too while it is
marked same as a named or a tied link (`pr_link_root`, `held.TIED_LINKS`) or belongs to a task the hub knows worked on
the pull request (`pr_link_task`): the row's, a named link's, one in a working role under a named link (`OWNING_ROLES`,
`pr_involvement_pull`) or one that gave a record of it (`pull_record_outside_by_pull`). In doubt the hub does not merge,
a person still can. A name (`agent-platform pr name`) ends that doubt. Once the organization lists the repository only
the named links count here: the row is a leftover then, and the core pull request has its own (`off_at`)."""
_OWN_NAME = (
    "SELECT n.org_id, n.repo, n.number FROM hub.pr_link_pull n"
    " WHERE n.wg_id = {link}.wg_id AND n.epoch = {link}.epoch AND n.tag = {link}.tag"
)
_LINK_GROUP = {"wg": "{link}.wg_id", "root": f"({_ROOT.format(a='{link}')})"}
_GROUP_NAMES = (
    held.MEMBERS.format(**_LINK_GROUP)
    + " JOIN hub.pr_link_pull n ON n.wg_id = g.wg_id AND n.epoch = g.epoch AND n.tag = g.tag"
)
_TIED_PULL = (
    "SELECT z.org_id, z.repo, z.number FROM "
    + held.TIED_PULL.format(**_LINK_GROUP).replace("{newest}", _TIE_OF)
    + f" z(org_id, repo, number) WHERE NOT EXISTS (SELECT 1 FROM {_GROUP_NAMES})"
)
NAMED_PULL = (
    f"(SELECT o.org_id, o.repo, o.number FROM ({_OWN_NAME}"
    f" UNION ALL SELECT min(n.org_id::text)::uuid, min(n.repo), min(n.number) FROM {_GROUP_NAMES}"
    f" WHERE NOT EXISTS ({_OWN_NAME}) HAVING count(DISTINCT (n.org_id, n.repo, n.number)) = 1) o WHERE "
    + held.TIED.format(**_LINK_GROUP, pull="o.org_id, o.repo, o.number").replace("{newest}", _TIE_OF)
    + " IS NOT FALSE)"
)
"""The one pull request the link `{link}` (a row of `hub.pr_link`) says it is by a name: its own one, else the name the
links marked same with it agree on - none where they contradict each other, as `agent_hub.pulls.linked` spreads none,
and none where the hub's own records tie a link of the group to another pull request (`held.TIED`)."""
LINK_PULL = f"(SELECT * FROM {NAMED_PULL} np UNION ALL {_TIED_PULL})"
"""`NAMED_PULL`, or, while no link of the group has a name, the pull request of a repository the organization took off
its list that the hub's own records tie them to (`held.TIED_PULL`). So a setting of one link never reaches a pull
request the link may not be."""
OWN_TIE = (
    "(SELECT u.org_id, u.full_name, mp.number FROM (SELECT {link}.wg_id, {link}.epoch, {link}.tag, {link}.task_id) g"
    " CROSS JOIN LATERAL (" + TIE + ") mp(repo_id, number) JOIN hub.core_repo u ON u.id = mp.repo_id)"
)
"""The pull request the hub's own records tie the link `{link}` itself to (`TIE`), listed or not. Where `LINK_PULL` says
one as well it is the same: it says none that a tie of the group contradicts."""
GROUP_TIE = (
    f"({_TIED_PULL} AND EXISTS (SELECT 1 FROM "
    + held.MEMBERS.format(**_LINK_GROUP)
    + " WHERE (g.epoch, g.tag) <> ({link}.epoch, {link}.tag)))"
)
"""The pull request of a link without a name or a tie of its own by the ties of the links marked same with it: nothing,
and no tie read, for a link marked same with no other one."""
_READ_ROOT = {"wg": "r.wg_id", "root": "(r.root_epoch, r.root_tag)"}


def read_groups(asked: str) -> str:
    """The `WITH` of a statement that reads many links `l` of `hub.pr_link` at once (`asked`: the condition that holds
    for them): `named_pull`, the rows of `NAMED_PULL` of each of these links by its key, `group_tie`, the row of
    `GROUP_TIE` of each of their groups by its root (`READ_NAMED_PULL`, `READ_GROUP_TIE`), and `links_off`, the pull
    requests of these links for which `LINKS_OFF` holds (`READ_LINKS_OFF`). What holds for a group - the
    name its links agree on, whether a tie contradicts a name, the pull request its ties say - is worked out once per
    group and name and not once per link: the ties of a group are read for all its links, so asked for each of 200
    links of one pull request they took 1.3 s (`tests/platform/hub/contexts/test_pr_link_tied_timing.py`)."""
    root = "coalesce(l.same_epoch, l.epoch) AS root_epoch, coalesce(l.same_tag, l.tag) AS root_tag"
    names = (
        held.MEMBERS.format(**_READ_ROOT)
        + " JOIN hub.pr_link_pull n ON n.wg_id = g.wg_id AND n.epoch = g.epoch AND n.tag = g.tag"
    )
    roots = "SELECT DISTINCT wg_id, root_epoch, root_tag FROM asked"
    same_root = "d.wg_id = a.wg_id AND d.root_epoch = a.root_epoch AND d.root_tag = a.root_tag"
    return (
        # the links asked for, each with its group's root and its own name
        f"WITH asked AS MATERIALIZED (SELECT l.wg_id, l.epoch, l.tag, l.task_id, {root}, n.tag IS NOT NULL AS named,"
        " n.org_id,"
        " n.repo, n.number FROM hub.pr_link l LEFT JOIN hub.pr_link_pull n ON n.wg_id = l.wg_id AND n.epoch = l.epoch"
        f" AND n.tag = l.tag WHERE {asked}),"
        # the one name the links of a group agree on, for the groups of the links without a name of their own
        " agreed AS MATERIALIZED (SELECT r.wg_id, r.root_epoch, r.root_tag, min(n.org_id::text)::uuid AS org_id,"
        f" min(n.repo) AS repo, min(n.number) AS number FROM ({roots} WHERE NOT named) r"
        f" CROSS JOIN LATERAL (SELECT n.org_id, n.repo, n.number FROM {names}) n"
        " GROUP BY r.wg_id, r.root_epoch, r.root_tag HAVING count(DISTINCT (n.org_id, n.repo, n.number)) = 1),"
        # what each link says by a name: its own one, else the one of its group
        " said AS MATERIALIZED (SELECT a.wg_id, a.epoch, a.tag, a.root_epoch, a.root_tag, a.org_id, a.repo, a.number"
        " FROM asked a WHERE a.named UNION ALL SELECT a.wg_id, a.epoch, a.tag, a.root_epoch, a.root_tag, d.org_id,"
        f" d.repo, d.number FROM asked a JOIN agreed d ON {same_root} WHERE NOT a.named),"
        # the pull requests the ties of each group say, read once per group: a pull request of 200 links with a name
        # of their own each has 200 names, and its ties read for each of them took 0.9 to 1.1 s for one call
        " ties AS MATERIALIZED (SELECT r.wg_id, r.root_epoch, r.root_tag, z.org_id, z.repo, z.number"
        " FROM (SELECT DISTINCT wg_id, root_epoch, root_tag FROM said) r CROSS JOIN LATERAL "
        + held.TIES_OF.format(**_READ_ROOT).replace("{newest}", _TIE_OF)
        + " z(org_id, repo, number)),"
        # no name that a tie of the group contradicts (`held.TIED` of the name is not false): once per group and name
        " allowed AS MATERIALIZED (SELECT r.* FROM (SELECT DISTINCT wg_id, root_epoch, root_tag, org_id, repo, number"
        " FROM said) r WHERE NOT EXISTS (SELECT 1 FROM ties z WHERE z.wg_id = r.wg_id"
        " AND z.root_epoch = r.root_epoch AND z.root_tag = r.root_tag"
        " AND (z.org_id, z.repo, z.number) IS DISTINCT FROM (r.org_id, r.repo, r.number))),"
        " named_pull AS MATERIALIZED (SELECT a.wg_id, a.epoch, a.tag, a.org_id, a.repo, a.number FROM said a"
        f" JOIN allowed d ON {same_root} AND (d.org_id, d.repo, d.number) = (a.org_id, a.repo, a.number)),"
        # the pull request the ties of a group say, for the groups of more than one link and without a name; `OFFSET 0`
        # keeps the ties from being read for the other groups
        f" group_tie AS MATERIALIZED (SELECT r.wg_id, r.root_epoch, r.root_tag, z.org_id, z.repo, z.number FROM"
        f" (SELECT r.* FROM ({roots}) r WHERE (SELECT count(*) FROM (SELECT 1 FROM {held.MEMBERS.format(**_READ_ROOT)}"
        f" LIMIT 2) two) > 1 AND NOT EXISTS (SELECT 1 FROM {names}) OFFSET 0) r CROSS JOIN LATERAL "
        + held.TIED_PULL.format(**_READ_ROOT).replace("{newest}", _TIE_OF)
        + " z(org_id, repo, number)),"
        # every pull request one of these links may be - the one its own tie says in a repository off the list, the
        # one the ties of its group say, the one it says by a name - once each, and which of them a link set `off`
        # holds: `LINKS_OFF` rests on the pull request alone, so it is asked once per pull request and not once per
        # link (200 links of one pull request each read its 200 tied links and their ties, 1.0 s for one call)
        " pulls AS MATERIALIZED (SELECT u.org_id, u.full_name AS repo, mp.number FROM asked g CROSS JOIN LATERAL ("
        + TIE
        + ") mp(repo_id, number) JOIN hub.core_repo u ON u.id = mp.repo_id AND u.unlisted_at IS NOT NULL"
        " UNION SELECT a.org_id, a.repo, a.number FROM group_tie a"
        " UNION SELECT a.org_id, a.repo, a.number FROM named_pull a),"
        f" links_off AS MATERIALIZED (SELECT p.org_id, p.repo, p.number FROM pulls p WHERE {LINKS_OFF})"
    )


READ_NAMED_PULL = (
    "(SELECT a.org_id, a.repo, a.number FROM named_pull a"
    " WHERE a.wg_id = {link}.wg_id AND a.epoch = {link}.epoch AND a.tag = {link}.tag)"
)
"""`NAMED_PULL` of the link `{link}` in a statement that begins with `read_groups`."""
READ_GROUP_TIE = (
    "(SELECT a.org_id, a.repo, a.number FROM group_tie a"
    f" WHERE a.wg_id = {{link}}.wg_id AND (a.root_epoch, a.root_tag) = ({_ROOT.format(a='{link}')}))"
)
"""`GROUP_TIE` of the link `{link}` in a statement that begins with `read_groups`."""
READ_LINKS_OFF = "EXISTS (SELECT 1 FROM links_off o WHERE (o.org_id, o.repo, o.number) = (p.org_id, p.repo, p.number))"
"""`LINKS_OFF` of the pull request `p` in a statement that begins with `read_groups`: `p` is one of the pull requests a
link asked for may be, each of which `links_off` was asked once."""
_AMONG = f"(fm.wg_id, {_ROOT.format(a='fm')}) IN (SELECT o.wg_id, o.root_epoch, o.root_tag FROM offs o)"
_ITSELF_OFF = (
    "(fm.outcome IS DISTINCT FROM 'merged' AND EXISTS (SELECT 1 FROM hub.pr_link_auto_merge fs"
    " WHERE fs.wg_id = fm.wg_id AND fs.epoch = fm.epoch AND fs.tag = fm.tag AND fs.setting = 'off'"
    " AND fs.repo_id IS NULL))"
)
"""The link `fm` itself is set `off`, by the primary key: `offs` leaves the named and the tied ones out."""
OFF_AMONG: LiteralString = _outside_off(
    f"(EXISTS (SELECT 1 FROM {_NAMED} WHERE {_AMONG})"
    f" OR EXISTS (SELECT 1 FROM {TIED_LINKS.format(pull='p')} fm WHERE {_AMONG} OR {_ITSELF_OFF}))",
    # every task is one lookup here, so none is worth the sort that leaves the double ones out
    f"EXISTS (SELECT 1 FROM {_WORKED.replace(' UNION ', ' UNION ALL ')}"
    " WHERE ft.task_id IN (SELECT o.task_id FROM offs o))",
)
"""`OUTSIDE_OFF` over the unnamed links set `off` that `offs` read once, for a statement that asks it of many rows: the
links of a task are not walked again for each row."""
OFFS: LiteralString = (
    "WITH offs(wg_id, root_epoch, root_tag, task_id) AS MATERIALIZED"
    f" (SELECT fl.wg_id, {_ROOT.format(a='fl')}, fl.task_id FROM hub.pr_link_auto_merge fs"
    " JOIN hub.pr_link fl ON fl.wg_id = fs.wg_id AND fl.epoch = fs.epoch AND fl.tag = fs.tag"
    " WHERE fs.setting = 'off' AND fs.repo_id IS NULL AND fl.outcome IS DISTINCT FROM 'merged'"
    f" AND {_UNKNOWN_PULL})"
)
"""The start of a statement that asks `OFF_AMONG` of many rows: the links set `off` of which nothing says which pull
request they are (`_UNKNOWN_PULL`), by `pr_link_auto_merge_off`."""


RELEASE_ROWS = 50
"""The most holds one `RELEASE` ends: it runs in a person's request under the global audit lock as well."""
RELEASED: LiteralString = (
    "p.org_id = %(org)s AND p.state = 'open' AND p.merge_failure = 'held:opt_out' AND NOT " + OFF_AMONG
)
"""The rows `p` whose hold `RELEASE` ends, after `OFFS`."""
ENDS: LiteralString = (
    f" ORDER BY p.id LIMIT {RELEASE_ROWS} FOR NO KEY UPDATE OF p SKIP LOCKED)"
    " UPDATE hub.pull_record_pull u SET merge_failure = CASE WHEN u.merge_asked = u.merge_head THEN 'held:asked' END"
    " FROM free WHERE u.id = free.id RETURNING u.id"
)
"""The end of a statement that ends the holds of the rows `p` it selects as `free`."""
RELEASE: LiteralString = (
    OFFS + ", free AS MATERIALIZED (SELECT p.id FROM hub.pull_record_pull p WHERE " + RELEASED + ENDS
)
"""End the hold `held:opt_out` of the organization's rows that no `off` holds any more, whatever ended it - a setting, a
name, a mark, a merged link - and whether or not the pull request is ready for its merge now, without a build and
without a read of GitHub. A head the hub asked for before stays with a person: its hold is `held:asked` from then on, as
the next build would say (`outside_merge.ASKED_BEFORE`); who can merge it does not change, and what ended the `off` is
audited itself. It runs in the transaction of a person's setting (`agent_hub.automerge.store.set_link`), so
nobody has to tell there which pull requests the link held - by its name, a mark, its task, a role or a record -, and in
`records.outside_follow.settle` right after every other change. One range of `pull_record_pull_opt_out`, which holds the
rows held for an `off` alone, and the unnamed links set `off` read once (`pr_link_auto_merge_off`). What is beyond
`RELEASE_ROWS` ends in the next transaction of `settle`; what another transaction holds is left out here, and the job
looks for it again until it is free (`records.outside_follow.LEFT`)."""
PULL_OFF = (
    "(EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND "
    + off_at("p", "r.id", "%(number)s")
    + ") OR EXISTS (SELECT 1 FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.repo = %(repo)s"
    " AND p.number = %(number)s AND " + OUTSIDE_OFF + "))"
)
"""Whether any link the hub keeps for the pull request `repo` (its full name as the hub keeps it) `number` of the
organization `org` is set `off`: of every session and task, under every key epoch it was tagged with (a key rotation
never re-tags a link) - an opt-out holds for the pull request, the strictest setting wins (incident of 2026-12-22:
DFXswiss/app#1981 was merged under a merge order through an older session's link left `inherit` while the newest one was
`off`). A pull request outside the core repositories is found by its row (`pull_record_pull_key`, `OUTSIDE_OFF`)."""
OPT_OUT = (
    f"SELECT {PULL_OFF}"
    " OR EXISTS (SELECT 1 FROM hub.pr_link_auto_merge WHERE wg_id = %(wg)s AND epoch = %(epoch)s AND tag = %(tag)s"
    " AND setting = 'off'),"
    " (SELECT enabled FROM hub.auto_merge_release WHERE wg_id = %(wg)s)"
)
"""The person's opt-outs `for_task` honours, in one statement: any link of the pull request set `off` (`PULL_OFF`), or
the link the registration names (`epoch`, `tag`) set `off`; and the workgroup's switch, by its primary key."""
HEAD_MOVED = (
    "EXISTS (SELECT 1 FROM hub.core_pull hp WHERE hp.repo_id = {repo} AND hp.number = {number}"
    " AND hp.head_sha <> {state}.head_sha)"
)
"""Whether the pull request (`{repo}`, `{number}`) has another head than the one the `hub.auto_merge_state` row aliased
`{state}` was decided on: one probe of the unique key of `hub.core_pull`. The hub stops auto-merge of a link for the
refusals of one head, so a `stopped` of an older head holds no new one (`agent_hub.automerge.store.Link.done`). A row
without a head is of no older one."""
OPEN_LINK = (
    "hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " JOIN hub.task t ON t.id = l.task_id"
    " WHERE ct.repo_id = {repo} AND ct.number = {number} AND t.state <> 'closed' AND l.outcome IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.auto_merge_state e WHERE e.wg_id = l.wg_id AND e.epoch = l.epoch"
    " AND e.tag = l.tag AND (e.state = 'merged' OR (e.state = 'stopped' AND NOT "
    + HEAD_MOVED.replace("{state}", "e")
    + ")))"
)
"""The links of a pull request (`{repo}`, `{number}`) auto-merge would still take, as `FROM` and `WHERE`: the task that
owns the link is open, the link has no outcome and auto-merge of it has not ended - a `stopped` of an older head ends
nothing (`HEAD_MOVED`) - (`agent_hub.automerge.store.Link`:
`task_open`, `ended`, `done`; the joins of `agent_hub.automerge.hubfacts._CANDIDATE`). A task that only read the pull
request or commented on it has an involvement of the link and does not own it, so it lends no order to merge."""
COORDINATOR_HOLD = (
    f"SELECT EXISTS (SELECT 1 FROM {OPEN_LINK.format(repo='r.id', number='%(number)s')} AND l.wg_id = %(wg)s),"
    " EXISTS (SELECT 1 FROM hub.auto_merge_release s JOIN hub.credential k ON k.id = s.identity_id"
    " JOIN hub.github_enablement g ON g.identity_id = k.id AND g.wg_id = s.wg_id"
    " WHERE s.wg_id = %(wg)s AND k.kind = 'github' AND k.owner_kind = 'org' AND k.owner_id = r.org_id),"
    " EXISTS (SELECT 1 FROM hub.core_repo o CROSS JOIN LATERAL " + settings_of("o.id", "%(number)s") + " a"
    " JOIN hub.pr_link l ON l.wg_id = a.wg_id AND l.epoch = a.epoch"
    " AND l.tag = a.tag AND l.outcome IS DISTINCT FROM 'merged'"
    " WHERE o.org_id = r.org_id AND o.full_name = r.full_name"
    " AND (COALESCE((a.conditions ->> 'github_approvals')::integer, 0) > 0"
    " OR COALESCE((a.conditions ->> 'quiet_minutes')::integer, 0) > 0"
    " OR COALESCE(a.conditions -> 'checks', '[]'::jsonb) <> '[]'::jsonb))"
    " FROM hub.core_repo r"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""What `coordinator_hold` judges, in one statement by the keys of the pull request (`settings_of`):
whether the workgroup has a link of it that auto-merge would still take (`OPEN_LINK`), whether the workgroup has its
merge account (as `agent_hub.automerge.store.Link.account`), and whether a link of it that is not `merged` has
conditions of its own - of every session, task and workgroup, as an opt-out holds for the pull request (`off_at`). The
link auto-merge would take counts only in the
listed, coordinated repository (`PULL`): an unlisted row of the same name keeps its old task links. A link's conditions
count in every row of the name, as `PULL_OFF` takes an opt-out: a link tagged before the listing still asks for them."""


CONDITIONS = (
    "EXISTS (SELECT 1 FROM hub.core_repo o CROSS JOIN LATERAL " + settings_of("o.id", "{number}") + " a"
    " JOIN hub.pr_link l ON l.wg_id = a.wg_id AND l.epoch = a.epoch"
    " AND l.tag = a.tag AND l.outcome IS DISTINCT FROM 'merged'"
    " WHERE o.org_id = r.org_id AND o.full_name = r.full_name"
    " AND (COALESCE((a.conditions ->> 'github_approvals')::integer, 0) > 0"
    " OR COALESCE((a.conditions ->> 'quiet_minutes')::integer, 0) > 0"
    " OR COALESCE(a.conditions -> 'checks', '[]'::jsonb) <> '[]'::jsonb))"
)
"""Whether a link of the core pull request `{number}` of the repository `r` that is not `merged` has conditions of its
own - required approvals, a quiet time or named checks - of every session, task and workgroup, also of a task that was
closed since: the probe of `COORDINATOR_HOLD` (`settings_of`)."""
OWNER_HOLD = (
    f"SELECT EXISTS (SELECT 1 FROM {OPEN_LINK.format(repo='r.id', number='%(number)s')}),"
    " EXISTS (SELECT 1 FROM hub.auto_merge_release s JOIN hub.credential k ON k.id = s.identity_id"
    " JOIN hub.github_enablement g ON g.identity_id = k.id AND g.wg_id = s.wg_id"
    " WHERE s.wg_id = %(wg)s AND k.kind = 'github' AND k.owner_kind = 'org' AND k.owner_id = r.org_id), "
    + CONDITIONS.format(number="%(number)s")
    + " FROM hub.core_repo r"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""What `owner_hold` judges, in one statement by the keys of the pull request: whether any workgroup has a link of it
that auto-merge would take (`OPEN_LINK`, of every workgroup: the link decides then), whether the request's workgroup -
the organization's default one - has its merge account, and the link conditions (`CONDITIONS`), the probes of
`COORDINATOR_HOLD`."""
OWNER_HELD = {0: "link_opened", 1: "no_merge_account", 2: "link_conditions"}
"""The reason of each column of `OWNER_HOLD` that holds the merge, in their order."""


def owner_hold(connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int) -> str | None:
    """Why the hub's merge of an owner's pull request no task links (`OWNER`) may not be written, None when nothing
    holds it (ADR-695, addendum of 2026-12-29): `link_opened` when a link auto-merge would take appeared since the
    handover - that link decides the pull request, with its own conditions -, `no_merge_account`, and `link_conditions`
    when a link that outlived its task still asks for approvals, a quiet time or checks, which this path does not judge.
    The executor asks it with every check, also at each look in GitHub's merge queue."""
    row = connection.execute(OWNER_HOLD, {"org": org, "wg": wg, "repo": repo, "number": number}).fetchone()
    if row is None:
        return "pull_unknown"
    opened, account, conditions = row
    if opened:
        return OWNER_HELD[0]
    if not account:
        return OWNER_HELD[1]
    return OWNER_HELD[2] if conditions else None


def coordinator_hold(connection: Connection, *, org: UUID, wg: UUID, repo: str, number: int) -> str | None:
    """Why the merge the orchestration handed over (`COORDINATOR`) may not be written, None when nothing holds it:
    `task_closed`, `no_merge_account` or `link_conditions`. Its assessor takes all three as given (ADR-1661 step 3), as
    auto-merge never does for a link. Conditions of a link are not judged here, only their presence: a refused handoff
    is not tried again for its head, while auto-merge decides such a link of an open task at every report."""
    row = connection.execute(COORDINATOR_HOLD, {"org": org, "wg": wg, "repo": repo, "number": number}).fetchone()
    if row is None:
        return "pull_unknown"
    open_link, account, conditions = row
    if not open_link:
        return "task_closed"
    if not account:
        return "no_merge_account"
    return "link_conditions" if conditions else None


PIN = (
    "INSERT INTO hub.merge_operation (operation_id, wg_id, task_id, actor_id, repo, number, head_sha, epoch, tag,"
    " answer, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
PINNED = (
    "SELECT task_id, actor_id, repo, number, head_sha, epoch, tag, answer FROM hub.merge_operation"
    " WHERE operation_id = %s"
)


@dataclass(frozen=True)
class Target:
    """What a session's `github.merge` asks for (`for_task`): the pull request, the head and the pull request's link
    tag under the workgroup's key of `epoch` (its link row, for the opt-out)."""

    repo: str
    number: int
    head_sha: str
    epoch: int
    tag: str


def for_task(
    connection: Connection,
    owner: UUID,
    wg: UUID,
    task: UUID,
    target: Target,
    *,
    operation: UUID,
    now: datetime,
    ended: list[UUID] | None = None,
) -> dict[str, Any]:
    """The merge request a platform session asks for with its operation `github.merge` (ADR-1905, module docstring):
    `target`'s pull request at exactly its head, into the base the hub's reader keeps for it, as the person the session
    acts for - the task owner `owner`, whose write rights the registration checked (H2) - under that person's grant,
    with the operation's ID as the request's key. The answer is pinned with the operation (`PIN`); `pinned` answers a
    repetition from it.

    The answer is `{"merge_request": <request>}` or `{"error": <code>, "reason": <reason>?}` (no exception: the
    registration that asks stays one transaction and records its own decision): `not_found` for a pull request the hub
    keeps linked to no task but another, `rights_denied` with `release_pull`, `opt_out`, `switch_off` or `no_grant`,
    `merge_outdated` with the reason of a refused request (`TASK_REASONS`). `ended` as in `create`; a request named
    there that a refusal put back did not end, so `note_ended` notes nothing for it."""
    answer = _for_task(connection, owner, wg, task, target, key=str(operation), now=now, ended=ended)
    connection.execute(
        PIN,
        (
            operation,
            wg,
            task,
            owner,
            target.repo.lower(),
            target.number,
            target.head_sha,
            target.epoch,
            target.tag,
            Jsonb(answer),
            now,
        ),
    )
    return answer


def pinned(connection: Connection, operation: UUID, task: UUID, target: Target) -> dict[str, Any] | None:
    """The answer `for_task` pinned with `operation` for the person it pinned then (`actor_id`), None when it pinned
    none. A repetition that names another pull request, head, link or task than the first is no repetition:
    `409 id_conflict`, never a new request."""
    row = connection.execute(PINNED, (operation,)).fetchone()
    if row is None:
        return None
    first = (row[0], row[2], row[3], row[4], row[5], row[6])
    again = (task, target.repo.lower(), target.number, target.head_sha, target.epoch, target.tag)
    if first != again:
        raise HubError("id_conflict")
    return cast(dict[str, Any], row[7])


def _for_task(
    connection: Connection,
    owner: UUID,
    wg: UUID,
    task: UUID,
    target: Target,
    *,
    key: str,
    now: datetime,
    ended: list[UUID] | None,
) -> dict[str, Any]:
    name = target.repo.lower()
    if not REPO_NAME.fullmatch(name):
        return {"error": "params_invalid", "reason": "repo"}
    org = rights.wg_org(connection, wg)
    if org is None:
        return {"error": "not_found"}
    found = connection.execute(OWN, {"org": org, "repo": name, "number": target.number, "task": task}).fetchone()
    if found is None:
        return {"error": "not_found"}
    base = str(found[0])
    refused_here = _scope_refusal(connection, wg, target, base, org=org, task=task)
    if refused_here is not None:
        return {"error": "rights_denied", "reason": refused_here}
    try:
        with connection.transaction():  # a savepoint: a refusal leaves the registration's own writes as they are
            made = _request(
                connection,
                owner,
                wg,
                repo=name,
                number=target.number,
                base=base,
                head_sha=target.head_sha,
                key=key,
                now=now,
                granted=True,
                ended=ended,
            )
    except HubError as refused:
        return _task_refusal(refused)
    return {"merge_request": made}


def _scope_refusal(connection: Connection, wg: UUID, target: Target, base: str, *, org: UUID, task: UUID) -> str | None:
    """Why a session's request is outside its scope (module docstring), None when it is not: a release base
    (`release_pull`), a link the person set off under any key epoch (`opt_out`, `OPT_OUT`), the workgroup's switch off
    (`switch_off`)."""
    if is_release(base):
        return "release_pull"
    params = {
        "org": org,
        "repo": target.repo.lower(),
        "number": target.number,
        "task": task,
        "wg": wg,
        "epoch": target.epoch,
        "tag": target.tag,
    }
    off, enabled = cast(tuple[Any, Any], connection.execute(OPT_OUT, params).fetchone())
    if off:
        return "opt_out"
    return "switch_off" if enabled is False else None


def _task_refusal(refused: HubError) -> dict[str, Any]:
    """The refusal of a person's request (`_request`) in the form the session's operation names (`for_task`)."""
    reason = (refused.detail or {}).get("reason")
    if refused.code == "forbidden" and reason == "no_grant":
        return {"error": "rights_denied", "reason": "no_grant"}
    if refused.code == "conflict" and reason in TASK_REASONS:
        return {"error": "merge_outdated", "reason": str(reason)}
    if refused.code == "not_found":
        return {"error": "not_found"}
    return {"error": "rights_denied", "reason": "refused"}


def _request(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    base: str,
    head_sha: str,
    key: str,
    now: datetime,
    granted: bool = False,
    ended: list[UUID] | None = None,
) -> dict[str, Any]:
    """A person's request of `create` and `for_task` (module docstring), after the caller checked the person's write
    rights. `granted`: only a grant covers it, also for an admin (a session's request). `ended`: as in `create`."""
    org = cast(UUID, rights.wg_org(connection, wg))
    name = repo.lower()  # its form the route's model has checked (`models.MergeRequestBody`, `Repo`)
    release_text.refuse_unapproved(name, base, "api")  # ADR-1821, before the grant: whatever grant the person holds
    _lock(connection, org, name, number)
    again = connection.execute(
        f"SELECT {COLUMNS} FROM hub.merge_request WHERE wg_id = %s AND actor_kind = 'user' AND actor_id = %s"
        " AND idempotency_key = %s",
        (wg, user, key),
    ).fetchone()
    if again is not None:
        if not _same(again, name, number, base, head_sha):
            raise HubError("conflict", detail={"reason": "idempotency_mismatch"})
        unchanged()
        return view(again)
    grant = None
    if granted or not grants.admin_merges(connection, org, user, base):
        grant = grants.covering(connection, wg, person=user, repo=name, base=base, now=now)
        if grant is None:
            raise HubError("forbidden", detail={"reason": "no_grant"})
    _checked_pull(connection, org=org, wg=wg, repo=name, number=number, base=base, head=head_sha)
    if freeze.frozen(connection, org):
        raise HubError("conflict", detail={"reason": "frozen"})
    row = _insert(
        connection,
        org=org,
        wg=wg,
        repo=name,
        number=number,
        base=base,
        head=head_sha,
        actor=user,
        origin=API,
        grant=grant,
        order=None,
        key=key,
        now=now,
        ended=ended,
    )
    return view(row)


def enqueue_automatic(
    connection: Connection,
    wg: UUID,
    *,
    origin: str,
    repo: str,
    number: int,
    base: str,
    head_sha: str,
    key: str,
    now: datetime,
    order: UUID | None = None,
) -> dict[str, Any]:
    """A merge request of the hub's own automatic paths (ADR-1660 section 3): auto-merge, a merge order or the
    coordinator decided the merge. Never a release base (no blanket automatic merge into `staging` or `main`), and
    pinned and checked like a person's request; the executor revalidates it the same way. The same `origin` and key
    again answer the first request."""
    if origin not in AUTOMATIC:
        raise ValueError("origin")
    name = repo.lower()
    if not REPO_NAME.fullmatch(name):
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    if is_release(base):
        raise HubError("request_invalid", detail={"pointers": ["/base"]})
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    _lock(connection, org, name, number)
    again = connection.execute(
        f"SELECT {COLUMNS} FROM hub.merge_request WHERE wg_id = %s AND actor_kind = 'hub' AND origin = %s"
        " AND idempotency_key = %s",
        (wg, origin, key),
    ).fetchone()
    if again is not None:
        if not _same(again, name, number, base, head_sha):
            raise HubError("conflict", detail={"reason": "idempotency_mismatch"})
        return view(again)
    outside, owner = origin == OUTSIDE, origin == OWNER
    _checked_pull(
        connection, org=org, wg=wg, repo=name, number=number, base=base, head=head_sha, outside=outside, owner=owner
    )
    if freeze.frozen(connection, org):
        raise HubError("conflict", detail={"reason": "frozen"})
    row = _insert(
        connection,
        org=org,
        wg=wg,
        repo=name,
        number=number,
        base=base,
        head=head_sha,
        actor=None,
        origin=origin,
        grant=None,
        order=order,
        key=key,
        now=now,
    )
    return view(row)


EXECUTE_JOB = basewait.EXECUTE_JOB
_FACTS_KEPT = (
    "UPDATE hub.merge_request SET looked_at = NULL WHERE id IN (SELECT m.id FROM hub.merge_request m"
    " WHERE m.org_id = %s AND m.repo = %s AND m.number = %s AND m.state = 'queued' AND m.enqueued_at IS NULL"
    " AND m.reason = %s AND m.looked_at IS NOT NULL FOR UPDATE SKIP LOCKED)"
)


def facts_kept(connection: Connection, org: UUID, repo: str, number: int) -> bool:
    """The facts of the pull request were just kept: its live request that waits for them (`policy.FACTS_PENDING`) is
    due in the executor's next pass, not only `executor.FACTS_RECHECK_SECONDS` after its last look. Whether there was
    one (the unique index `merge_request_live`); one the executor holds right now is left to its own recheck."""
    done = connection.execute(_FACTS_KEPT, (org, repo, number, policy.FACTS_PENDING))
    return bool(done.rowcount)


_ENDED_PULL = (
    "SELECT r.id, m.number FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id"
    " AND r.full_name = m.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " WHERE m.id = %s AND m.ended_at IS NOT NULL"
)
"""The core pull request of a merge request that ended: its primary key and the unique name of a listed repository."""


def note_ended(pool: ConnectionPool[Connection], request: UUID) -> None:
    """After the commit of what may have ended the merge request, of any origin, also without a link: the coordinator's
    next step of its pull request is due (`agent_hub.coordinator.noted`), so it does not wait for the sweep. A request
    that did not end, or of no core repository, notes nothing. A failed read is only logged: the caller's own work is
    committed, and the sweep takes the step then.

    One statement (`_ENDED_PULL`), by the primary key of the request and the unique name of its repository, at most one
    row. Its worst time is measured by `test_every_statement_of_the_executors_job_stays_below_the_maximum`
    (`tests/platform/hub/merging/test_merging_timing.py`) on about 103,000 merge requests and 51 repositories with
    51,000 pull requests, for a request that ended and one that did not."""
    try:
        with pool.connection() as connection:
            found = connection.execute(_ENDED_PULL, (request,)).fetchone()
    except psycopg.Error:
        LOG.exception("merge request=%s: its end could not be noted", request)
        return
    if found is not None:
        noted.note_pull((found[0], int(found[1])))


_WRITTEN = (
    "SELECT 1 FROM hub.merge_request m JOIN hub.person_act a ON a.id = m.person_act"
    " WHERE m.id = %s AND (a.written_at IS NOT NULL OR m.unconfirmed_at IS NOT NULL)"
)
"""The person's own account may have merged already (`agent_hub.personacts`), or the person's request took the place
of one whose merge may have gone through (`unconfirmed_at`, `_end_stopped`, `_end_refused`) and so carries that
uncertainty on: a cancel only marks the request, and what the hub sees at GitHub ends it (`agent_hub.personacts.settle`;
Review 2 of #4445 at 3f45d4e5, finding 3). The primary keys of both rows."""


UNCONFIRMED_WAITING = frozenset({"merge_unconfirmed", "merge_unconfirmed_workflows"})
"""The reasons of a request that waits after a refusal that may hide a merge (`executor.UNCONFIRMED_WAITING`, which
asserts it is the same set): a cancel only marks it, so the hub's facts decide first, 10 minutes at most (`cancel`)."""
assert all(f"'{reason}'" in _STOPPED_END for reason in UNCONFIRMED_WAITING)  # the same reasons (`_end_stopped`)


def _marks_only(row: tuple[Any, ...]) -> bool:
    """A cancel of the request `row` only marks it `cancel_requested`: it runs, waits in its base's merge queue
    (`enqueued_at`), or waits after a refusal that may hide a merge (`UNCONFIRMED_WAITING`)."""
    return row[14] == "running" or row[24] is not None or row[15] in UNCONFIRMED_WAITING


_STOP_TRIED = (
    "UPDATE hub.merge_request SET cancel_requested = true, reason = 'merge_unconfirmed',"
    " unconfirmed_at = coalesce(unconfirmed_at, %s), updated_at = %s, looked_at = NULL WHERE id = %s"
    f" RETURNING {COLUMNS}"
)
"""Stop a queued request of the executor an earlier write of which may have merged (`_tried`): it waits for the hub's
facts as one a cancel stopped after a refusal that may hide a merge (`executor.WAITING`, `_STOPPED_WAITING`), so it
ends `merged` with them, else `cancelled` after `executor.CONFIRM_SECONDS`, also without a writer; the primary key.
`looked_at` was the time of the unclear answer: kept, the pass an event begins would leave the request out."""


def stopped(answer: dict[str, Any]) -> bool:
    """Whether the request a cancel answered (`cancel`) waits for the hub's facts now."""
    return answer["state"] == "queued" and answer["reason"] in UNCONFIRMED_WAITING


def _tried(row: tuple[Any, ...]) -> bool:
    """A queued request of the executor an earlier write of which may have merged (`executor._hides`): an attempt
    before - an unclear answer, a read that failed after one, or a lease that ran out while a worker held it, which may
    have crashed after GitHub merged and before the record (Review 2 of #4452, finding 3) - and it does not wait in the
    merge queue nor for the hub's facts already. A cancel then only stops it (`_STOP_TRIED`), never ends it at once."""
    return row[14] == "queued" and int(row[17]) > 0 and row[24] is None and row[15] not in UNCONFIRMED_WAITING


def _settled(row: tuple[Any, ...]) -> bool:
    """A cancel changes nothing of the request `row`: it ended, or it is marked `cancel_requested` already where a mark
    is all a cancel writes (`_marks_only`)."""
    return row[14] not in ("queued", "running") or (bool(row[16]) and _marks_only(row))


def cancel(
    connection: Connection, user: UUID, wg: UUID, request: UUID, *, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` (`wg:write` or an active admin of the
    organization, `grants.may_ask`): the requesting person or an admin of the organization. A queued request ends
    `cancelled` at once; a running one, and a queued one that waits in its base's merge queue (`enqueued_at`), is marked
    `cancel_requested`, which the executor honours before its write or by taking it out of the merge queue first; an
    ended one stays as it is. A queued one that waits after a refusal that may hide a merge (`UNCONFIRMED_WAITING`) is
    marked as well and answered `queued` with the mark: it keeps waiting for the hub's facts, ends `merged` where they
    show the merge and `cancelled` instead of `failed` at the latest after 10 minutes (`executor.CONFIRM_SECONDS`,
    `executor._unsettled_end`), also while the organization is frozen or no writer is available (`executor.WAITING`),
    so a merge whose facts arrive within that limit is never recorded `cancelled` (follow-up of #4428). Until then the
    request holds its pull request: a new request for it is refused `duplicate`, but the merge a person's own account
    writes ends it `cancelled` with the reason `superseded` and takes its place (`_end_stopped`). That person's request
    carries the uncertainty on (`unconfirmed_at`): a cancel before its write only marks it as well, and
    `agent_hub.personacts.settle` ends it `merged` by the facts or `cancelled` after the same wait (`_WRITTEN`). A
    queued request an earlier write of which may have merged - an attempt before, such as a lease taken back after its
    worker stopped - is stopped the same way and waits from the cancel (`_tried`, `_STOP_TRIED`).

    A request the read finds ended, or marked already where a mark is what a cancel writes, is answered from that read
    without a row lock: the lock made such a repetition a write transaction with a durable commit of its own that
    changed nothing (ADR-1191 section 4). Only a request to change is locked and read again, so a request that ended or
    was marked between the two reads stays as it is."""
    grants.require_ask(connection, wg, user)
    if session:
        raise HubError("mode_needs_instruction")
    row = connection.execute(_ONE, (request, wg)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[8] != user and not rights.can(connection, user, rights.ORG_ADMIN, org_id=row[1]):
        raise HubError("forbidden")
    if _settled(row):
        unchanged()
        return view(row)
    row = cast(tuple[Any, ...], connection.execute(f"{_ONE} FOR UPDATE", (request, wg)).fetchone())  # never deleted
    if _settled(row):
        unchanged()  # ended or marked between the read and the lock
        return view(row)
    written = connection.execute(_WRITTEN, (request,)).fetchone() is not None
    if _tried(row):  # an earlier write may have merged: the cancel stops it, the hub's facts settle it
        changed = connection.execute(_STOP_TRIED, (now, now, request)).fetchone()
    elif not _marks_only(row) and not written:
        changed = connection.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', updated_at = %s, ended_at = %s"
            f" WHERE id = %s RETURNING {COLUMNS}",
            (now, now, request),
        ).fetchone()
    else:
        changed = connection.execute(
            f"UPDATE hub.merge_request SET cancel_requested = true, updated_at = %s WHERE id = %s RETURNING {COLUMNS}",
            (now, request),
        ).fetchone()
    done = cast(tuple[Any, ...], changed)
    audit(connection, done, "cancel", now=now, actor=user)
    return view(done)
