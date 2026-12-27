"""What is missing for the merge of an idle task's own open pull requests (ADR-076 section 2, rule 6), from what the hub
keeps per pull request: the reader's row (`hub.core_pull`, ADR-1137) and the stored decision (`hub.core_pull_decision`,
ADR-1869). Nothing here asks GitHub and nothing decides a merge: the decision is only read.

The pull requests of a task are its links of a session without an outcome (the gate `store._LINK_OPEN`), named by
`hub.pr_link_pull`; one the hub already knows as merged or closed is left out, although its link has no outcome yet.
`lack(pull)` is the first of these that holds:

1. `pull_unread`: the hub keeps no row of the pull request (the link is not named, or its repository is not listed);
1a. `pull_late_<cause>`: the hub did not order the review of its head, or start its light checks after a clean Review 1,
   in time - an error of the hub, with its cause (`agent_hub.coordinator.machine.State.late`, from the state of the
   coordinator that leads it at exactly this head for this task; one this hub has no reason for is `silent`);
2. `pull_draft`: it is a draft;
3. `pull_conflict`: GitHub's last answer for exactly this head is a conflict (also while a push to the base makes the
   hub ask again);
4. `pull_checks_red`: a check of the head failed;
5. ready, when the hub's decision for exactly the current head and state of the row names no open
   condition - or, in a repository the hub only reads (`coordinated` false) and never decides, when the stored
   `merge_ready` holds: `pull_hub_merge` where the hub merges it by itself (the verdict `merge` while the
   switch `hub_self_merge` is on and the workgroup has a valid merge account, unless a link of the pull
   request or the workgroup is set off), else `merge`: a person merges it;
6. `pull_review_defects`: a review of the head has defects, a review record of exactly the head names a merge blocker,
   or a GitHub review requests changes;
7. `pull_review_missing`: a review that is asked for is missing at the head;
8. `pull_checks_running`, `pull_checks_missing`: the checks of the head run, or did not run;
9. `pull_person`: a label names a person the pull request waits for (`waits_for`);
10. `pull_held`: another condition of the decision is open (`frozen`, `protected_path`, `pr_text`, `earlier_open` ...);
11. `pull_undecided`: the hub has no decision for the current head and state of the row yet, or it still waits for
    GitHub's merge state.

Which reviews are asked for says the decision of the head; without one both are, except for a release pull request and a
Review 2 that follows the merge (`agent_hub.automerge.selfmerge.review2_after`). A code of the decision that the newer
row of the reader already answers (a review that arrived since) names nothing missing: the next pass decides anew.

A push to the base makes GitHub compute the merge state again and the hub decide again, although nothing of the pull
request changed. While its row changed at most `SETTLES` ago, a task whose record names what only a decision says
(`DECIDED`) therefore keeps that reason instead of `pull_undecided` (`_settled`), so the status does not flip and nobody
is notified twice; whatever the row itself says is missing is named at once.

`furthest(...)` names one code for several pull requests: the one furthest from its merge, in the order of
`derive.PULL_LACKS`. A statement reads `LINKS` links of each task, the newest first; the older ones of a task with more
follow page by page, at most `PAGES` of them. A task with still more is at best `pull_unread`, because the hub did not
look at all of them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import MERGE, PULL_LACKS, PULL_LATE

Connection = psycopg.Connection[Any]
LINKS = 50
"""The open links of one task a statement reads: a bound of its work, whatever a task links."""
PAGES = 10
"""The statements a read sends at most for tasks with more than `LINKS` open links."""
READY = ("merge", "person")
"""The verdicts of a head whose every condition holds (`agent_hub.mergepolicy.contract.VERDICTS`)."""
CLEAN, DEFECTS = "no_defect", "defects"
REVIEW_CODES = frozenset({"review1", "review2", "release_reviews", "merge_blockers", "changes_requested"})
CHECK_CODES = frozenset({"checks", "checks_without_ci", "named_checks", "release_gate", "migrations"})
OPEN_CODES = frozenset({"not_mergeable", "draft", "closed", "facts", "assessment_unavailable"})
"""Codes that say the hub waits for GitHub's state or for its own next pass, not for a condition of its own."""
WAITS_FOR = "waits_for"
UNREAD = "pull_unread"
DECIDED = frozenset({MERGE[1], "pull_hub_merge", "pull_person", "pull_held"})
"""The reasons of a record that only a decision of the hub gives."""
SETTLES = timedelta(minutes=10)
"""How long after the newest change of a row the hub's next decision is awaited before `pull_undecided` is named."""


@dataclass(frozen=True)
class Pull:
    """What the hub keeps of one open pull request (module docstring)."""

    kept: bool = True
    """The hub keeps a row of it; every other field is empty otherwise."""
    draft: bool = False
    conflict: bool = False
    ci: str = "none"
    release: bool = False
    coordinated: bool = True
    merge_ready: bool = False
    review1: str | None = None
    """The result of the newest counted Review 1 at exactly the head, None without one."""
    review2: str | None = None
    blockers: int = 0
    """The merge blockers of the review records of exactly the head."""
    changes_requested: bool = False
    """GitHub's review decision of the pull request requests changes."""
    verdict: str | None = None
    """The verdict of the hub's decision for exactly the current head and state of the row, None without one (also while
    it is `unknown`)."""
    codes: frozenset[str] = frozenset()
    """The open conditions the decision names."""
    hub_merges: bool = False
    """The hub merges a head with the verdict `merge` by itself."""
    review2_after: bool = False
    """Review 2 follows the merge."""
    late: str | None = None
    """Why its review or its light checks did not start in time, None while they are not late."""


def _ready(pull: Pull) -> str | None:
    """Rule 5: who merges a pull request that lacks nothing, None while something is missing."""
    if not pull.coordinated:
        return MERGE[1] if pull.merge_ready else None
    if pull.verdict not in READY or pull.codes:
        return None
    return "pull_hub_merge" if pull.verdict == "merge" and pull.hub_merges else MERGE[1]


def _review(pull: Pull) -> str | None:
    """Rules 6 and 7."""
    if pull.verdict is None:
        first, second = not pull.release, not pull.release and not pull.review2_after
    else:
        both = "release_reviews" in pull.codes
        first, second = both or "review1" in pull.codes, both or "review2" in pull.codes
    asked = [result for wanted, result in ((first, pull.review1), (second, pull.review2)) if wanted]
    blocked = "merge_blockers" in pull.codes and pull.blockers > 0
    changes = "changes_requested" in pull.codes or (pull.verdict is None and pull.changes_requested)
    if blocked or changes or DEFECTS in asked:
        return "pull_review_defects"
    return "pull_review_missing" if any(result != CLEAN for result in asked) else None


def _checks(pull: Pull) -> str | None:
    """Rule 8."""
    if pull.ci == "pending":
        return "pull_checks_running"
    missing = bool(pull.codes & CHECK_CODES) or (pull.verdict is None and pull.ci != "success")
    return "pull_checks_missing" if missing else None


def _other(pull: Pull) -> str:
    """Rules 9 to 11."""
    if WAITS_FOR in pull.codes:
        return "pull_person"
    return "pull_held" if pull.codes - REVIEW_CODES - CHECK_CODES - OPEN_CODES else "pull_undecided"


def lack(pull: Pull) -> str:
    """What the pull request lacks for its merge (module docstring): a code of `derive.PULL_LACKS`, or `merge` when only
    a person's merge is missing."""
    if not pull.kept:
        return "pull_unread"
    if pull.late is not None:
        code = f"pull_late_{pull.late}"
        return code if code in PULL_LATE else "pull_late_silent"
    if pull.draft:
        return "pull_draft"
    if pull.conflict:
        return "pull_conflict"
    if pull.ci == "failure":
        return "pull_checks_red"
    return _ready(pull) or _review(pull) or _checks(pull) or _other(pull)


ORDER = {code: place for place, code in enumerate((*PULL_LACKS, MERGE[1]))}


def furthest(codes: Iterable[str]) -> str | None:
    """The code furthest from the merge, None without any."""
    return min(codes, key=ORDER.__getitem__, default=None)


def _settled(code: str, *, changed: bool, stored: str | None) -> str:
    """`code`, or the reason of the last decision the task's record still names while the hub decides again after a
    change of the row (module docstring)."""
    return stored if code == "pull_undecided" and changed and stored is not None and stored in DECIDED else code


def _query(page: int = 0) -> str:
    """The statement of the links `page * LINKS` to `(page + 1) * LINKS` of each task, newest first; one more row than
    `LINKS` says that there is a next page."""
    from agent_hub.mergepolicy.engine import HEAD_BLOCKERS  # noqa: PLC0415 - the merging area reaches this package
    from agent_hub.merging.requests import off_at  # noqa: PLC0415 - as above
    from agent_hub.pulls import review_source  # noqa: PLC0415 - as above

    shown = review_source.SHOWN
    reviews = "".join(
        f" CASE WHEN {shown[f'review{run}_on_head']} THEN {shown[f'review{run}_result']} END," for run in (1, 2)
    )
    return (
        "SELECT k.task, x.* FROM unnest(%(tasks)s::uuid[]) AS k(task) CROSS JOIN LATERAL ("
        "SELECT p.id IS NOT NULL, coalesce(p.state, n.state), p.draft,"
        " p.mergeable = 'conflict' AND p.mergeable_head_sha = p.head_sha, p.ci, p.release, r.coordinated,"
        f" {shown['merge_ready']},{reviews}"
        f" {HEAD_BLOCKERS}, d.verdict, d.blockers, r.full_name, p.base,"
        # the hub merges for a workgroup with a valid merge account (`agent_hub.automerge.store`, `Link.blocker`)
        f" p.id IS NOT NULL AND NOT {off_at('o', 'p.repo_id', 'p.number')}"
        " AND EXISTS (SELECT 1 FROM hub.auto_merge_release w JOIN hub.credential c ON c.id = w.identity_id"
        " JOIN hub.github_enablement e ON e.identity_id = c.id AND e.wg_id = w.wg_id"
        " WHERE w.wg_id = l.wg_id AND w.enabled AND c.kind = 'github' AND c.owner_kind = 'org'"
        " AND c.owner_id = n.org_id),"
        " p.review_decision = 'CHANGES_REQUESTED',"
        # the coordinator's state of the pull request at this head: the task's own one or one of its `others`
        " (SELECT s.state ->> 'late' FROM hub.task_mode m CROSS JOIN LATERAL (SELECT m.driver_state AS state UNION ALL"
        " SELECT m.driver_state -> 'others' -> (r.full_name || '#' || p.number)) s"
        " WHERE m.task_id = k.task AND m.mode = 'coordinator' AND m.state = 'on' AND s.state ->> 'late' IS NOT NULL"
        " AND s.state ->> 'repo' = r.full_name AND s.state ->> 'number' = p.number::text"
        " AND s.state ->> 'head' = p.head_sha LIMIT 1),"
        " p.changed_at > %(settling)s,"
        " (SELECT a.reason FROM hub.task_attention a WHERE a.task_id = k.task)"
        " FROM (SELECT wg_id, epoch, tag FROM hub.pr_link WHERE task_id = k.task AND session_id IS NOT NULL"
        # literal bounds: the planner sees them also in a generic plan
        f" AND outcome IS NULL ORDER BY created_at DESC, tag LIMIT {LINKS + 1} OFFSET {page * LINKS}) l"
        " LEFT JOIN hub.pr_link_pull n ON n.wg_id = l.wg_id AND n.epoch = l.epoch AND n.tag = l.tag"
        " LEFT JOIN hub.core_repo r ON r.org_id = n.org_id AND r.full_name = n.repo AND r.unlisted_at IS NULL"
        " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = n.number"
        " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
        " AND d.head_sha = p.head_sha AND d.assessed_sha = p.head_sha AND d.verdict NOT IN ('unknown', 'ended')"
        # decided on the newest state of the row (`agent_hub.merging.conditions.PULL`, `outdated`)
        " AND d.source_changed_at IS NOT DISTINCT FROM p.changed_at"
        f"{review_source.join()}) x"
    )


def _pull(row: tuple[Any, ...]) -> Pull:
    """The `Pull` of a row of the statement (after the task and the state)."""
    from agent_hub.automerge import selfmerge  # noqa: PLC0415 - the automerge area reaches this package

    kept, _state, draft, conflict, ci, release, coordinated, ready, first, second = row[:10]
    if not kept:
        return Pull(kept=False)
    blockers, verdict, codes, repo, base, account, changes, late = row[10:]
    return Pull(
        draft=bool(draft),
        conflict=bool(conflict),
        ci=ci or "none",
        release=bool(release),
        coordinated=bool(coordinated),
        merge_ready=bool(ready),
        review1=first,
        review2=second,
        blockers=int(blockers or 0),
        changes_requested=bool(changes),
        verdict=verdict,
        codes=frozenset(codes or ()),
        hub_merges=selfmerge.on() and bool(account),
        review2_after=selfmerge.review2_after(str(repo), str(base)),
        late=late,
    )


def lacks_sent(connection: Connection, task_ids: Sequence[UUID], now: datetime) -> Callable[[], dict[UUID, str]]:
    """What the open pull requests of each task lack (`furthest`), by task; a task without an open one is left out. One
    statement for all of them, sent now, its answer read by the returned function
    (`agent_hub.attention.store.read_inputs_all`), which reads the next `LINKS` links of the tasks that have more, a
    statement a page, until all are read, a late start is found (nothing else is further from its merge) or `PAGES` were
    read."""
    if not task_ids:
        return dict
    from agent_hub.automerge import review_columns  # noqa: PLC0415 - the automerge area reaches this package
    from agent_hub.pulls import review_source  # noqa: PLC0415 - as above

    params = {"settling": now - SETTLES, **review_source.params(review_columns.records())}
    sent = connection.execute(_query(), {"tasks": list(task_ids), **params})

    def answer() -> dict[UUID, str]:
        found: dict[UUID, str] = {}
        page, rows = 0, sent.fetchall()
        while True:
            links: dict[UUID, int] = {}
            for task, *rest in rows:
                task_id = cast(UUID, task)
                links[task_id] = links.get(task_id, 0) + 1
                if rest[1] in ("merged", "closed"):
                    continue
                *facts, changed, stored = rest
                code = _settled(lack(_pull(tuple(facts))), changed=bool(changed), stored=stored)
                found[task_id] = min(found.get(task_id, code), code, key=ORDER.__getitem__)
            more = [task_id for task_id, count in links.items() if count > LINKS]
            more = [task_id for task_id in more if found.get(task_id) not in PULL_LATE]
            if not more:
                return found
            page += 1
            if page == PAGES:
                for task_id in more:
                    found[task_id] = min(found.get(task_id, UNREAD), UNREAD, key=ORDER.__getitem__)
                return found
            rows = connection.execute(_query(page), {"tasks": more, **params}).fetchall()

    return answer
