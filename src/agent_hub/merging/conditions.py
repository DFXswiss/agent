"""`GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions` (`wg:read`): every condition of the hub's
merge of one pull request as a tree (`agent_hub.mergepolicy.tree`, contracts/changes/HUB-MERGE-REQUESTS.md).

It reads the hub's own tables only, in at most five statements, each by a key or an index range of one pull request
(ADR-1191), and judges nothing itself:

- `PULL`: the reader's row of the pull request, its kept facts, the stored decision with the outcome of every rule
  (`hub.core_pull_decision.rules`) and the view the background stored for this page with its time (`shown_rules`),
  with the entries of its reviews (`tree.reviewed`), the draft flag, the hub's newest start of its light checks, the
  organization's freeze and the job or wait of the coordinator that leads it for a task of the workgroup; no row,
  `404 not_found`, unless a task of the workgroup is linked to it (as `agent_hub.merging.requests.PULL`);
- `CHECKS`: the check runs and statuses of the head and of GitHub's merge commit, and how long a running one usually
  takes;
- `REVIEWS`: the review records of the head and the harm of each merge blocker, never a text of a finding,
  only while the switch `records_decide` is on (`review_columns.records`);
- `WORKGROUP`: the workgroup's kept merge constraints, its auto-merge switch and account, whether a link of the pull
  request is set off, the extra conditions of its links and whether a person's merge order covers it;
- `REQUESTS`: whether another merge into the base runs and the newest merge request of the pull request into it.

What was judged or built for another base than the one of now counts for nothing, as what is of another head: the rules
and the stage of the decision (`tree.Tree`), the view, the kept facts and GitHub's merge commit they name, and a merge
request into the base before. A pull request moved to another base shows the hub's own rows until the next decision.

The extra conditions of several links of one pull request are taken together, each at its strictest.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.automerge import check_details, hubfacts, ignores, mergerules, review_columns
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.automerge.store import conditions_of
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.mergepolicy import constraints, engine, tree
from agent_hub.mergepolicy.kept import state_of
from agent_hub.merging import policy
from agent_hub.merging.requests import PULL_OFF
from agent_hub.orgs import rights
from agent_hub.pulls import leftovers
from agent_hub.records.lists import DECIDING

Connection = psycopg.Connection[Any]
READ_AUDIT = "read.workgroup.merge_conditions"
VIEWED = ("approvals", "head_at", "check_details", check_rules.ROWS, hubfacts.EVIDENCE_CHECK, leftovers.KEY)
"""The keys of the kept facts `PULL` reads, each exactly as the facts have it (Review 2 of #4245): the view shows the
approvals, the time of the head and the details of the checks, and judges the facts by what `constraints.fact_states`
reads of them (`hubfacts.fresh`: the state of the rows and the mark of the judged evidence; the heavy checks of the
base's definition, whose statuses are no checks of the head, ADR-4552). A JSON null stays null,
since the enforcement reads a key with null as present: dropped, facts with a mark of null read as facts without one
and the view showed constraints as held that the enforcement refuses."""

PULL = (
    "SELECT r.id, r.org_id, p.state, p.base, p.head_sha,"
    " CASE WHEN p.mergeable_current THEN p.mergeable END, p.read_at, p.created_at,"
    # what the view shows of the kept facts and what `hubfacts.fresh` and `constraints.fact_states` read of them (the
    # state of the rows, the mark of the judged evidence, the approvals, the heavy checks, and whether the repository
    # owes the mark), each key exactly as the facts have it: absent where they lack it, a JSON null as null (`VIEWED`)
    " f.head_sha, CASE WHEN f.facts IS NULL THEN NULL WHEN jsonb_typeof(f.facts) <> 'object' THEN f.facts ELSE"
    " (SELECT COALESCE(jsonb_object_agg(e.key, e.value), '{}'::jsonb) FROM jsonb_each(f.facts) e WHERE e.key IN ("
    + ", ".join(f"'{key}'" for key in VIEWED)
    + ")) || jsonb_build_object('"
    + mergerules.NOTICE_OWED
    + "', "
    + mergerules.owes_notice("f.repo_id")
    + ") END, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, f.checks_read, f.merge_sha,"
    # the outcomes of an ended decision count for no pull request that is open again
    " d.head_sha, d.blockers, d.rule_version, d.assessed_at, d.facts_built_at,"
    " CASE WHEN d.verdict <> 'ended' OR p.state <> 'open' THEN d.rules END, COALESCE(z.frozen, false),"
    " (SELECT COALESCE((SELECT x.outcome FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key"
    " ORDER BY x.outcome = 'claimed' LIMIT 1), 'recorded') FROM hub.core_pull_intent i"
    " WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.head_sha = p.head_sha AND i.mode = 'live'"
    " AND i.kind IN ('ci_dispatch', 'ci_recover') ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1),"
    " d.source_changed_at IS DISTINCT FROM p.changed_at,"
    # the coordinator's state of the pull request at this head: the driver state's own one or one of its `others`, which
    # only the one task that drives it keeps (`agent_hub.coordinator.store.SOLE`)
    " (SELECT jsonb_build_object('job', k.state -> 'order' ->> 'kind', 'reason', k.state ->> 'wait_reason',"
    " 'late', k.state ->> 'late')"
    " FROM hub.core_pull_task dt JOIN hub.task o ON o.id = dt.task_id AND o.wg_id = w.id AND o.state <> 'closed'"
    " JOIN hub.task_mode tm ON tm.task_id = o.id AND tm.mode = 'coordinator' AND tm.state = 'on'"
    " CROSS JOIN LATERAL (SELECT tm.driver_state AS state UNION ALL"
    " SELECT tm.driver_state -> 'others' -> (r.full_name || '#' || p.number)) k"
    " WHERE dt.repo_id = p.repo_id AND dt.number = p.number AND k.state ->> 'repo' = r.full_name"
    " AND k.state ->> 'number' = p.number::text AND k.state ->> 'head' = p.head_sha"
    " ORDER BY dt.task_id = p.responsible_task DESC NULLS LAST, dt.task_id DESC LIMIT 1),"
    # the stored view of the outcomes with the time of its facts (`tree.view`, `tree.refreshed`), of a pull request that
    # is not open in its form from before the last reading (`tree.BEFORE`), the draft flag of the row and the base the
    # kept facts were built for
    f" CASE WHEN p.state = 'open' THEN d.shown_rules - ARRAY['{tree.BEFORE}', '{tree.BEFORE_FORMER}'] ELSE"
    f" COALESCE(d.shown_rules -> '{tree.BEFORE}', d.shown_rules -> '{tree.BEFORE_FORMER}', d.shown_rules)"
    " END, d.shown_facts_built_at, p.draft, f.base_ref"
    " FROM hub.wg w JOIN hub.core_repo r ON r.org_id = w.org_id AND r.full_name = %(repo)s"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    " LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id"
    " WHERE w.id = %(wg)s AND EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND t.wg_id = w.id)"
)
CHECKS = (
    "SELECT c.kind, c.name, c.workflow, c.status, c.conclusion, c.github_id, c.read_at, c.started_at,"
    " CASE WHEN c.kind = 'check_run' AND c.status = 'in_progress' THEN (SELECT percentile_cont(0.5) WITHIN GROUP"
    " (ORDER BY extract(epoch FROM u.completed_at - u.started_at)) FROM (SELECT e.started_at, e.completed_at"
    " FROM hub.core_check e WHERE e.repo_id = c.repo_id AND e.workflow = c.workflow AND e.name = c.name"
    " AND e.kind = 'check_run' AND e.conclusion = 'success' AND e.started_at IS NOT NULL"
    " AND e.completed_at IS NOT NULL ORDER BY e.completed_at DESC LIMIT 10) u) END, c.head_sha"
    " FROM hub.core_check c"
    " WHERE c.repo_id = %s AND c.head_sha = ANY(%s::text[]) AND c.kind IN ('check_run', 'status')"
)
"""The checks, and of each running one the median time of its last ten successful runs (`core_check_usual`)."""
REVIEWS = (
    "SELECT x.run, x.blockers, x.at, (SELECT COALESCE(jsonb_agg(jsonb_build_array(g.position, g.harm)"
    " ORDER BY g.position), '[]'::jsonb) FROM hub.pull_finding g"
    " WHERE g.record_id = x.id AND g.class = 'merge_blocker')"
    " FROM hub.pull_record x WHERE x.repo_id = %s AND x.number = %s AND x.head_sha = %s AND " + DECIDING
)
"""The review of each run that decides at a head, its own or the one carried over to it (ADR-2930)."""
WORKGROUP = (
    # the nine columns of `constraints.KEPT`, by the workgroup instead of by a merge request
    "SELECT %(base)s::text, c.scope_seq, c.passed_verdicts, c.checks_green, c.github_approvals, c.protected_branches,"
    " (SELECT e.scope_seq FROM hub.event e WHERE e.scope_id = %(wg)s AND e.kind = 'settings.workgroup'"
    " ORDER BY e.scope_seq DESC LIMIT 1), c.disputed_at IS NOT NULL, c.separate_duties,"
    " COALESCE(s.enabled, true),"
    " EXISTS (SELECT 1 FROM hub.credential k JOIN hub.github_enablement g ON g.identity_id = k.id"
    " AND g.wg_id = %(wg)s WHERE k.id = s.identity_id AND k.kind = 'github' AND k.owner_kind = 'org'"
    " AND k.owner_id = %(org)s)," + PULL_OFF + ","
    " (SELECT COALESCE(jsonb_agg(l.conditions), '[]'::jsonb) FROM hub.pr_link_auto_merge l"
    " WHERE l.repo_id = %(repo_id)s AND l.number = %(number)s AND l.wg_id = %(wg)s AND l.setting <> 'off'),"
    " EXISTS (SELECT 1 FROM hub.auto_merge_order o JOIN hub.task t ON t.wg_id = o.wg_id AND t.owner_id = o.person_id"
    " JOIN hub.core_pull_task ct ON ct.task_id = t.id AND ct.repo_id = %(repo_id)s AND ct.number = %(number)s"
    " WHERE o.wg_id = %(wg)s AND o.ended_at IS NULL AND o.repo = %(repo)s AND o.base = %(base)s"
    " AND (o.until IS NULL OR %(created)s < o.until))"
    " FROM (SELECT 1) one"
    " LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = %(wg)s AND c.org_id = %(org)s"
    " LEFT JOIN hub.auto_merge_release s ON s.wg_id = %(wg)s"
)
REQUESTS = (
    "SELECT EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = %(org)s AND m.repo = %(repo)s"
    " AND m.base = %(base)s AND m.state = 'running' AND m.number <> %(number)s),"
    " q.head_sha, q.origin, q.state, q.reason, COALESCE(q.ended_at, q.updated_at)"
    " FROM (SELECT 1) one LEFT JOIN LATERAL (SELECT * FROM hub.merge_request n WHERE n.org_id = %(org)s"
    " AND n.repo = %(repo)s AND n.number = %(number)s AND n.base = %(base)s"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1) q ON true"
)
"""The running request of the base (`merge_request_running`) and the newest one of the pull request into this base
(`merge_request_newest`): a person's approval of a merge into another base is none for this one."""
UNREAD: tuple[constraints.State, ...] = (
    (constraints.UNREAD, None),
    (constraints.NOT_GREEN, None),
    (constraints.APPROVALS, None),
)
"""The constraints on the head while the hub keeps none of the workgroup it may trust: nobody knows what is asked."""


def strictest(stored: Sequence[Any]) -> Conditions:
    """The extra conditions of every link of the pull request together, each at its strictest."""
    found = [conditions_of(one) for one in stored if isinstance(one, dict)]
    return Conditions(
        github_approvals=max((one.github_approvals for one in found), default=0),
        checks=tuple(dict.fromkeys(name for one in found for name in one.checks)),
        quiet_minutes=max((one.quiet_minutes for one in found), default=0),
    )


def _named_state(
    names: tuple[str, ...], read: bool, found: Sequence[tree.Check], heavy: frozenset[str] = frozenset()
) -> str:
    """The state of the checks the links name, as `hubfacts.named_checks` takes it: of one of the contexts `heavy` only
    a check run counts (`leftovers.asked`)."""
    if not names:
        return "none"
    if not read:
        return "failure"
    names = leftovers.asked(names, heavy, ((check.kind, check.name) for check in found))
    if not names:
        return "success"
    runs = [
        {"name": check.name, "status": check.status, "conclusion": check.conclusion}
        for check in found
        if check.kind == "check_run"
    ]
    statuses = [
        {"context": check.name, "state": "pending" if check.status == "pending" else check.conclusion}
        for check in found
        if check.kind == "status" and check.name not in heavy
    ]
    return check_rules.named_state(names, runs, statuses)


def _executor_ready(org: UUID) -> bool:
    """Whether the hub's executor can merge for the organization now, from memory, as auto-merge asks it before it hands
    a merge over (`automerge.store._writable`)."""
    writable = policy.hand_over_orgs()
    return policy.hands_over() and (writable is None or str(org).lower() in writable)


def _merge_check_changed(rows: Sequence[tuple[Any, ...]], head: str, decided_at: datetime | None) -> bool:
    """Whether a check of GitHub's merge commit (`CHECKS`) that did not pass was written after the facts the decision
    used: `hub.core_pull.changed_at` moves for the checks of the head alone."""
    return decided_at is not None and any(
        of != head and read_at > decided_at and conclusion not in ("success", "neutral", "skipped")
        for _kind, _name, _workflow, _status, conclusion, _id, read_at, _started, _usual, of in rows
    )


def _details(kept: Any) -> tree.Details | None:
    """The kept details of the checks (`check_details`); None for a build without them."""
    if not isinstance(kept, dict):
        return None
    return tree.Details(
        not_started=tuple((str(name), waits is True) for name, waits in kept["not_started"]),
        helpers=frozenset(kept["helpers"]),
        time_limit=frozenset(kept["time_limit"]),
        ignores=tuple((str(row), str(reason)) for row, reason in kept.get(ignores.KEY, ())),
    )


def source(connection: Connection, wg: UUID, repo: str, number: int, now: datetime) -> tree.Source:
    """What the hub keeps of the pull request (module docstring); `404 not_found` for one the workgroup does not
    hold."""
    pull = connection.execute(PULL, {"wg": wg, "repo": repo, "number": number}).fetchone()
    if pull is None:
        raise HubError("not_found")
    (repo_id, org, state, base, head, mergeable, read_at, created) = pull[:8]
    (built_head, facts, failure, built_at, source_at, changed_at, reader, read_error, read_failure) = pull[8:17]
    (checks_read, merge_sha, decided_head, blockers, version, assessed_at, facts_at, rules, frozen, start) = pull[17:27]
    shown_rules, shown_at, draft, built_base = pull[29:33]
    reviews_at = shown_rules.get("reviews_at") if isinstance(shown_rules, dict) else None
    of_now = built_head == head and built_base == base
    heads = [head, merge_sha] if of_now and merge_sha is not None else [head]
    current = facts if isinstance(facts, dict) and of_now else {}
    heavy = leftovers.of_facts(current)
    rows = connection.execute(CHECKS, (repo_id, heads)).fetchall()
    # what a heavy check of an earlier CI controller left is no check of the head, so the view does not show it as one
    rows = [row for row in rows if not (row[0] == "status" and row[1] in heavy)]
    found = tuple(tree.Check(*row[:9]) for row in rows)
    reviews = connection.execute(REVIEWS, (repo_id, number, head)).fetchall() if review_columns.records() else []
    keys = {"wg": wg, "org": org, "repo": repo, "repo_id": repo_id, "number": number, "base": base}
    row = cast(tuple[Any, ...], connection.execute(WORKGROUP, {**keys, "created": created}).fetchone())
    busy, *newest = cast(tuple[Any, ...], connection.execute(REQUESTS, keys).fetchone())
    kept = constraints.kept_states(row[:9])
    known = constraints.refusal(kept[:1]) is None
    green, approvals = known and bool(row[3]), int(row[4]) if known else 0
    of_head = [[check.kind, check.name, check.status, check.conclusion]
               for check, one in zip(found, rows, strict=True) if one[9] == head]  # fmt: skip
    fresh_row = (head, built_head, facts, failure, built_at, source_at, changed_at, reader, read_error, read_failure)
    held = constraints.fact_states((*fresh_row, checks_read, of_head), head, green, approvals, now, repo=repo)
    head_at = facts.get("head_at") if isinstance(facts, dict) and built_head == head else None  # of the commit alone
    counted = current.get("approvals")
    wanted = strictest(row[12])
    return tree.Source(
        head_sha=head,
        base=base,
        state=state,
        mergeable=mergeable,
        now=now,
        pull_read_at=read_at,
        rules=rules,
        decided_head=decided_head,
        decision_blockers=tuple(blockers or ()),
        policy_current=version == engine.VERSION,
        outdated=bool(pull[27]) or _merge_check_changed(rows, head, facts_at),
        shown_rules=shown_rules,
        shown_at=shown_at,
        reviews_at=None if reviews_at is None else parse_time(str(reviews_at)),
        draft=draft is True,
        executor_ready=_executor_ready(org),
        facts_at=facts_at,
        assessed_at=assessed_at,
        checks_read=checks_read is True,
        checks=found,
        details=_details(current.get(check_details.KEY)),
        start=start,
        reviews=tuple(
            tree.Review(int(run), int(count), at, tuple((int(place), str(harm)) for place, harm in harms))
            for run, count, at, harms in reviews
        ),
        kept=kept,
        kept_state=state_of(row[1], row[6], disputed=bool(row[7])),
        facts=held if known else UNREAD,
        green_asked=green or not known,
        approvals_asked=approvals if known else None,
        approvals=counted if type(counted) is int else None,
        head_at=None if head_at is None else parse_time(str(head_at)),
        named_state=_named_state(wanted.checks, checks_read is True and built_head == head, found, heavy),
        conditions=wanted,
        switch_on=bool(row[9]),
        account=bool(row[10]),
        set_off=bool(row[11]),
        ordered=bool(row[13]),
        frozen=bool(frozen),
        base_busy=bool(busy),
        attempt=None if newest[0] is None else tree.Attempt(*newest),
        driver=None if pull[28] is None else tree.Driver(**pull[28]),
    )


def read(connection: Connection, user: UUID, wg: UUID, pull: tuple[str, int], now: datetime) -> dict[str, Any]:
    """The route's answer (module docstring) for the pull request `pull`, its repository and number."""
    repo, number = pull
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    return {"repo": repo, "number": number, **tree.answer(source(connection, wg, repo, number, now), format_time)}
