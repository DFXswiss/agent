"""What is missing for the merge of an idle task's own open pull requests (ADR-076 section 2, rule 6), from what the hub
keeps per pull request: the reader's row (`hub.core_pull`, ADR-1137) and the stored decision (`hub.core_pull_decision`,
ADR-1869), outside the core repositories the row of its review records (`hub.pull_record_pull`). Nothing here asks
GitHub and nothing decides a merge: the decision is only read.

The pull requests of a task are its links of a session without an outcome (the gate `store.LINK_OPEN`), named by
`hub.pr_link_pull`; one the hub already knows as merged or closed is left out, although its link has no outcome yet. The
state the link's own read stored counts only while its newest read did not fail (as `agent_hub.pulls.linked`).
`lack(pull)` is the first of these that holds:

1. `pull_unread`: the hub keeps no row of the pull request (the link is not named, or neither the reader nor a review
   record knows it);
1a. `pull_late_<cause>`: the hub did not order the review of its head, or start its light checks after a clean Review 1,
   in time - an error of the hub, with its cause (`agent_hub.coordinator.machine.State.late`, from the state of the
   coordinator that leads it at exactly this head for this task; one this hub has no reason for is `silent`);
1b. `pull_many_rounds`, `pull_job_again`: the pull request does not converge, or the job of its head came again and
   again without a result (`agent_hub.coordinator.machine.State.repeats`, from the same state);
2. `pull_draft`: it is a draft;
3. `pull_conflict`: GitHub's last answer for exactly this head is a conflict (also while a push to the base makes the
   hub ask again);
4. `pull_checks_red`: a check of the head or of GitHub's merge commit failed, also the judgement of its migrations (the
   word the decision keeps beside its rule, `agent_hub.mergepolicy.tree.WORDS`; the one of the checks proves no failed
   check by itself, `GATED`, nor does the one of migrations the hub could not read, `hubfacts.MIGRATIONS_UNREAD`);
5. ready, when the hub's decision for exactly the current head and state of the row names no open condition, or only
   ones that keep the hub from merging and no person (`BY_A_PERSON`) - or, in a repository the hub only reads
   (`coordinated` false) and never decides, when the stored `merge_ready` holds, nobody requests changes and no label
   names a person: `pull_hub_merge` where the hub merges it by itself (`_hub_merges`), else `merge`: a person merges it;
6. `pull_review_defects`: a review of the head has defects, a review record of exactly the head names a merge blocker,
   or a GitHub review requests changes;
7. `pull_review_missing`: a review that is asked for is missing at the head;
8. `pull_checks_running`, `pull_checks_missing`: the checks run, or did not run;
9. `pull_person`: the pull request waits for a person (`agent_hub.personwaits`);
10. `pull_held`: another condition is open: one of the decision (`frozen`, `pr_text`, `earlier_open` ...) or one the
    link asks for beside it (`LINK_HOLDS`);
11. `pull_undecided`: the hub has no decision for the current head and state of the row yet, or it still waits for
    GitHub's merge state.

Which reviews are asked for says the decision of the head; without one both are, except for a release pull request and a
Review 2 that follows the merge (`agent_hub.automerge.selfmerge.review2_after`) and has no defects. A code of the
decision that the newer row of the reader already answers (a review that arrived since, a label that is gone) names
nothing missing: the next pass decides anew. A check of GitHub's merge commit does not move the row's time, so a
decision whose facts are older than such a check that did not pass counts as none (as `agent_hub.merging.conditions`
takes it), and a failed check of the merge commit is named also beside a newer one that runs.

Whether the decision still counts, and what of the hub holds the merge beside it, is what every page shows: the stored
`hub.core_pull.decision_hold` (`agent_hub.evaluation.hold`). While it says that the hub judges or reads the head again
(`STALE`: a new head, a changed row, facts that are too old, another merge policy), the decision counts as none, so
neither `merge` nor `pull_hub_merge` is said of it. A freeze or a gate it names is an open condition although the
decision does not know it yet (`GATES`), and where the hub's executor cannot merge, a person does (`NO_EXECUTOR`).

The hub merges a ready pull request by itself (`_hub_merges`) while the workgroup has a valid merge account and neither
it nor a link of the pull request is set off: with the verdict `merge` while the switch `hub_self_merge` is on, and with
the verdict `person` of a feature head that a person's merge order covers (`agent_hub.automerge.orders`). When its
merge of exactly this head was refused, stopped or cannot be handed over (`GAVE_UP`), a person merges it after all.

Outside the core repositories (`lack_outside`) the hub keeps the reviews of the head, and while it reads the repository
(`agent_hub.records.outside_read`) also the state GitHub names. Without that state a pull request whose reviews are
clean is `pull_unread`. The hub merges it once it asked for it (`merge_asked`), until that request ends; a build it
holds for a person names the person's merge (`OUTSIDE_PERSON`), any other hold `pull_held`. A request that ended without
the merge leaves it to a person, unless the build is held or the request was refused for what a person waits for as well
(`OPEN_TO_A_PERSON`). The hold and the request count only for the base GitHub names now, and an earlier pull request
that is open again holds it at once, whatever the hold says (`agent_hub.automerge.holds.OUTSIDE`). Where GitHub can show
no check for the head (`agent_hub.records.outside_ci`), clean reviews stand in for them, and the hub itself ends the
draft: such a pull request lacks neither, and its hold names what it waits for.

A push to the base makes GitHub compute the merge state again and the hub decide again, although nothing of the pull
request changed. A record that says `merge` therefore keeps it instead of `pull_undecided` (`_settled`) while the row
changed at most `SETTLES` ago, the hub found exactly this head ready before and the link is older than the record:
`merge` says that every pull request the task had then was finished, so it never stands for a later one, nor for a later
head. The decision names the head it found ready and keeps it while the next ones only wait for GitHub's state
(`ready_sha`, `agent_hub.evaluation.decide.READY_KEPT`). `pull_hub_merge` stays likewise, but only for the task's one
link. So the status does not flip and nobody is notified twice; whatever the row itself says is missing is named at
once. Outside the core repositories nothing is kept: the hub reads GitHub's merge state there with its own next read,
and until then `pull_undecided` is true.

`furthest(...)` names one code for several pull requests: the one furthest from its merge, in the order of
`derive.PULL_LACKS`. A statement reads `LINKS` links of each task, the newest first, and goes on after the last one it
read (`_START`). A refresh of a record reads at most `PAGES` of them. For a task with still more it keeps what the
record said when that is further from the merge, and the minute job (`agent_hub.attention.jobs`), which reads every link
(`every`), corrects it. While the record names no pull request - before the job's first read, and again after a turn of
work - such a task is at best `pull_unread`. The record of a failed task names its failure, so what it says of the pull
requests is its `need` (`_said`): with it an agent has the next step at one of them, without it at none.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub import personwaits
from agent_hub.attention.derive import (
    FAILED_DEFAULT,
    FAILED_REASONS,
    MERGE,
    PULL_LACKS,
    PULL_LATE,
    PULL_REPEATS,
    PULLS_UNFINISHED,
    RESTS,
)
from agent_hub.mergepolicy.contract import BY_A_PERSON, OPEN_CODES, OPEN_TO_A_PERSON

Connection = psycopg.Connection[Any]
LINKS = 50
"""The open links of one task a statement reads: a bound of its work, whatever a task links."""
PAGES = 10
"""The statements a refresh of a record sends at most for tasks with more than `LINKS` open links."""
NO_JIT: LiteralString = "SELECT pg_catalog.set_config('jit', 'off', true)"
"""`lacks_sent` reads without JIT compilation, local to the caller's transaction (as
`agent_hub.automerge.hubdecide.NO_JIT`): since the probes of `owners.HEAD_OWN` (ADR-695, addendum of 2026-12-29) the
estimate of a refresh of `jobs.BATCH` tasks passes `jit_above_cost`, and compiling took up to about 200 ms of one call,
the read of `jobs.PULLED` tasks below 10 ms (the measuring run of #4172)."""
READY = ("merge", "person")
"""The verdicts of a head whose every condition holds (`agent_hub.mergepolicy.contract.VERDICTS`)."""
CLEAN, DEFECTS = "no_defect", "defects"
REVIEW_CODES = frozenset({"review1", "review2", "release_reviews", "merge_blockers", "changes_requested"})
CHECK_CODES = frozenset({"checks", "checks_without_ci", "named_checks", "release_gate", "migrations"})
GATED = frozenset({"checks", "checks_without_ci"})
"""The rules whose word is `failure` also while a light check is missing or runs (`agent_hub.automerge.hubfacts`,
`_gate_holds`), so it says nothing: the checks of GitHub's merge commit say it themselves (`merge_known`), and the state
of the head's own checks is `Pull.ci`."""
STALE = ("new_commit", "facts_waiting", "policy_changed")
"""What the stored hold finds when the decision does not judge the present (`agent_hub.evaluation.hold`)."""
GATES = {
    "frozen": "frozen",
    "assessor_unavailable": "assessment_unavailable",
    "criteria_missing": "merge_criteria",
}
"""The findings of the stored hold that close every merge, each with the code a decision names it by."""
NO_EXECUTOR = "executor_unavailable"
"""The finding of the stored hold when nothing but the hub's executor is missing."""
WAITS_FOR = "waits_for"
GAVE_UP, LINK_HOLDS = "gave_up", "link_holds"
"""What the hub's own merge of the link says of the head (`Pull.attempt`)."""
OUTSIDE_PERSON = frozenset(
    f"held:{code}" for code in ("person", "not_admin", "release_base", "asked", "opt_out", *sorted(BY_A_PERSON))
)
"""The holds of a build outside the core repositories that leave the merge to a person; one of `BY_A_PERSON` and
`release_base` are named only while nothing else is open (`agent_hub.records.outside_merge.named`, `open_to_a_person`),
`asked` once the hub asked for the merge of the head and asks no second time, `opt_out` while a link of it is set
`off`, also only once nothing else is open."""


def only_a_person(hold: str) -> bool:
    """Whether a pull request outside the core repositories with this hold lacks nothing but a person's merge. Who can
    merge it in the end, also while something else is open, says `agent_hub.records.outside_merge.merger`."""
    return hold in OUTSIDE_PERSON


UNREAD, UNDECIDED, HUB_MERGE = "pull_unread", "pull_undecided", "pull_hub_merge"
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
    merge_ci: str | None = None
    """The state (`failure`, `pending`) of the checks of GitHub's merge commit that are newer than the decision and did
    not pass; None without one."""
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
    waits: bool = False
    """The pull request waits for a person (`agent_hub.personwaits`)."""
    verdict: str | None = None
    """The verdict of the hub's decision for exactly the current head and state of the row, None without one (also while
    it is `unknown`)."""
    codes: frozenset[str] = frozenset()
    """The open conditions the decision names."""
    words: frozenset[str] = frozenset()
    """The state words of its open conditions on checks: the decision's, for `GATED` those of the merge commit."""
    hub_merges: bool = False
    """The hub merges a head with this verdict by itself."""
    attempt: str | None = None
    """What the hub's own merge of the link says of the head: `GAVE_UP`, `LINK_HOLDS` or None."""
    review2_after: bool = False
    """Review 2 follows the merge."""
    late: str | None = None
    """Why its review or its light checks did not start in time, else what repeats without an end
    (`agent_hub.coordinator.machine.REPEATS`); None without either."""


@dataclass(frozen=True)
class Outside:
    """What the hub keeps of an open pull request outside the core repositories (`hub.pull_record_pull`)."""

    head: str
    review1: str | None = None
    """The result of the Review 1 record of exactly the head, None without one."""
    review2: str | None = None
    facts: Mapping[str, Any] | None = None
    """The state GitHub named at the hub's newest read, None while the hub does not read the repository."""
    hold: str | None = None
    """Why the hub does not ask for the merge (`merge_failure` of the build of exactly the head and base)."""
    request: str | None = None
    """The state of the newest merge request of exactly the head and base."""
    blockers: frozenset[str] = frozenset()
    """The conditions that request was refused for."""
    earlier_open: bool = False
    """An earlier pull request its text names is open now."""
    waits: bool = False
    """The pull request waits for a person (`agent_hub.personwaits`)."""


def _ready(pull: Pull) -> str | None:
    """Rule 5: who merges a pull request that lacks nothing, None while something is missing."""
    if not pull.coordinated:
        return MERGE[1] if pull.merge_ready and not pull.changes_requested and not pull.waits else None
    if pull.verdict is not None and pull.codes and pull.codes <= BY_A_PERSON:
        return MERGE[1]
    if pull.verdict not in READY or pull.codes:
        return None
    if not pull.hub_merges or pull.attempt == GAVE_UP:
        return MERGE[1]
    return None if pull.attempt == LINK_HOLDS else HUB_MERGE


def _review(pull: Pull) -> str | None:
    """Rules 6 and 7."""
    if pull.verdict is None:
        first, second = not pull.release, not pull.release and not pull.review2_after
    else:
        both = "release_reviews" in pull.codes
        first, second = both or "review1" in pull.codes, both or "review2" in pull.codes
    asked = [result for wanted, result in ((first, pull.review1), (second, pull.review2)) if wanted]
    blocked = pull.blockers > 0 and ("merge_blockers" in pull.codes or pull.verdict is None)
    changes = "changes_requested" in pull.codes or (pull.verdict is None and pull.changes_requested)
    follows = pull.verdict is None and not pull.release and pull.review2 == DEFECTS  # it follows, but its defects hold
    if blocked or changes or follows or DEFECTS in asked:
        return "pull_review_defects"
    return "pull_review_missing" if any(result != CLEAN for result in asked) else None


def _checks(pull: Pull) -> str | None:
    """Rule 8."""
    if "pending" in (pull.ci, pull.merge_ci) or "pending" in pull.words:
        return "pull_checks_running"
    missing = bool(pull.codes & CHECK_CODES) or (pull.verdict is None and pull.ci != "success")
    return "pull_checks_missing" if missing else None


def _other(pull: Pull) -> str:
    """Rules 9 to 11."""
    if pull.waits:
        return "pull_person"
    if pull.verdict in READY and not pull.codes and pull.attempt == LINK_HOLDS:
        return "pull_held"
    answered = REVIEW_CODES | CHECK_CODES | OPEN_CODES | BY_A_PERSON | {WAITS_FOR}
    return "pull_held" if pull.codes - answered else UNDECIDED


def lack(pull: Pull) -> str:
    """What the pull request lacks for its merge (module docstring): a code of `derive.PULL_LACKS`, or `merge` when only
    a person's merge is missing."""
    if not pull.kept:
        return UNREAD
    if pull.late is not None:
        named = (f"pull_{pull.late}", f"pull_late_{pull.late}")
        return next((code for code in named if code in PULL_REPEATS + PULL_LATE), "pull_late_silent")
    if pull.draft:
        return "pull_draft"
    if pull.conflict:
        return "pull_conflict"
    if "failure" in (pull.ci, pull.merge_ci) or "failure" in pull.words:
        return "pull_checks_red"
    return _ready(pull) or _review(pull) or _checks(pull) or _other(pull)


def _outside_merge(pull: Outside) -> str:
    """Who merges a pull request outside the core repositories whose reviews, checks and merge state are clean."""
    if pull.request in ("queued", "running", "merged"):
        return HUB_MERGE  # also until the hub reads that its own merge happened
    if pull.earlier_open:
        return "pull_held"
    if pull.hold is not None and pull.hold.startswith("held:"):
        return MERGE[1] if only_a_person(pull.hold) else "pull_held"
    if pull.request is None:
        return UNDECIDED
    # the hub asked and did not merge it: a person does, unless the refusal names what a person waits for as well
    return "pull_held" if pull.blockers & OPEN_TO_A_PERSON else MERGE[1]


def lack_outside(pull: Outside) -> str:
    """`lack` of a pull request outside the core repositories (module docstring)."""
    from agent_hub.records import outside_ci  # noqa: PLC0415 - the records area reaches this package

    facts = pull.facts
    state = facts or {}
    checks, reviews = state.get("checks"), (pull.review1, pull.review2)
    # where GitHub can show no check, clean reviews stand in for them and the hub lifts the draft itself
    stands = outside_ci.stands(state) and reviews == (CLEAN, CLEAN)
    rules = (
        # GitHub has another head than the reviews
        (UNREAD, facts is not None and state.get("head_sha") != pull.head),
        ("pull_draft", state.get("draft") is True and not stands),
        ("pull_conflict", state.get("mergeable") == "conflict"),
        ("pull_checks_red", checks == "failure"),
        ("pull_review_defects", DEFECTS in reviews),
        ("pull_review_missing", reviews != (CLEAN, CLEAN)),
        (UNREAD, facts is None),
        ("pull_checks_running", checks == "pending"),
        ("pull_checks_missing", checks != "success" and not stands),
        ("pull_person", pull.waits),
        (UNDECIDED, state.get("mergeable") != "clean"),
    )
    return next((code for code, holds in rules if holds), None) or _outside_merge(pull)


ORDER = {code: place for place, code in enumerate((*PULL_LACKS, MERGE[1]))}


def furthest(codes: Iterable[str]) -> str | None:
    """The code furthest from the merge, None without any."""
    return min(codes, key=ORDER.__getitem__, default=None)


def _settled(code: str, row: Mapping[str, Any], *, alone: bool) -> str:
    """`code`, or what the task's record still says while the hub decides again on the same head after a change of the
    row (module docstring); `alone`: the task has this one link."""
    if code != UNDECIDED or not (row["ready_before"] and row["link_older"]):
        return code
    if row["stored"] == MERGE[1]:
        return MERGE[1]
    person = row["last_verdict"] == "person" and not row["ordered"]
    hub = row["stored"] == HUB_MERGE and alone and row["account"] and not person
    return HUB_MERGE if hub else code


_FAILURES = frozenset(reason for _category, reason in (*FAILED_REASONS.values(), FAILED_DEFAULT))
"""The reasons of the record of a failed task."""


def _said(row: Mapping[str, Any]) -> str | None:
    """What the task's record says of the pull requests a refresh does not read: its reason. That of a failed task is
    its failure, so its `need` says it: that an agent has the next step at one of them, else that none has it."""
    if not (row["failed"] and row["stored"] in _FAILURES):
        return cast(str | None, row["stored"])
    return UNREAD if row["need"] == PULLS_UNFINISHED[1] else MERGE[1]


_START = (datetime(9999, 12, 31, tzinfo=UTC), 0, "")
"""The place before a task's newest link: its time, key epoch and tag, the order in which a statement reads them."""


def _merge_checks(newer: str = "") -> str:
    """The state (`failure`, `pending`) of the checks of GitHub's merge commit (`f` the facts of the head) that did not
    pass; null without one, and with the condition `newer` null while it holds for none of them. A run that is repeated
    replaces its row, so an older failed check beside a newer one is a failed check."""
    waits = f"WHEN bool_or({newer}) IS NOT TRUE THEN NULL " if newer else ""
    return (
        f"(SELECT CASE {waits}WHEN bool_or(c.conclusion = ANY(%(failure)s)) THEN 'failure'"
        " WHEN count(*) > 0 THEN 'pending' END"
        " FROM hub.core_check c WHERE c.repo_id = f.repo_id AND c.head_sha = f.merge_sha AND f.merge_sha <> p.head_sha"
        " AND c.kind IN ('check_run', 'status')"
        " AND coalesce(c.conclusion, '') NOT IN ('success', 'neutral', 'skipped'))"
    )


def _outside_request(column: str) -> str:
    """A column of the newest merge request of exactly the head and base outside the core repositories."""
    return (
        f"CASE WHEN u.merge_asked = u.head_sha THEN (SELECT q.{column} FROM hub.merge_request q"
        " WHERE q.org_id = u.org_id AND q.repo = u.repo AND q.number = u.number AND q.head_sha = u.head_sha"
        " AND q.base = u.facts ->> 'base_ref' ORDER BY q.created_at DESC, q.id DESC LIMIT 1) END"
    )


def _columns() -> dict[str, str]:
    """The columns of the statement after `coordinated` (`_query`) by the names `_pull`, `_outside`, `_settled` and
    `_said` read them with."""
    from agent_hub.automerge import holds, mergerules, orders  # noqa: PLC0415 - the automerge area reaches this package
    from agent_hub.mergepolicy.engine import HEAD_BLOCKERS  # noqa: PLC0415 - as above
    from agent_hub.merging.requests import off_at  # noqa: PLC0415 - as above
    from agent_hub.pulls import review_source  # noqa: PLC0415 - as above
    from agent_hub.records import outside  # noqa: PLC0415 - as above

    shown = review_source.SHOWN
    hold = "p.decision_hold -> 'found' ->> 'code'"
    decided = (
        "d.assessed_sha = p.head_sha AND d.source_changed_at IS NOT DISTINCT FROM p.changed_at"
        f" AND coalesce({hold}, '') <> ALL(%(stale)s::text[])"
    )
    return {
        "created_at": "l.created_at",
        "epoch": "l.epoch",
        "tag": "l.tag",
        "kept": "p.id IS NOT NULL",
        # outside the core repositories the newer of the hub's two reads
        "state": "coalesce(p.state, CASE WHEN u.state <> 'out_of_scope' AND (n.read_at IS NULL OR n.read_error"
        " IS NOT NULL OR u.read_at >= n.read_at) THEN u.state END,"
        " CASE WHEN n.read_error IS NULL THEN n.state END)",
        "draft": "p.draft",
        "conflict": "p.mergeable = 'conflict' AND p.mergeable_head_sha = p.head_sha",
        "ci": "p.ci",
        "release": "p.release",
        "merge_ready": shown["merge_ready"],
        "review1": f"CASE WHEN {shown['review1_on_head']} THEN {shown['review1_result']} END",
        "review2": f"CASE WHEN {shown['review2_on_head']} THEN {shown['review2_result']} END",
        "blockers": HEAD_BLOCKERS,
        "changes": "p.review_decision = 'CHANGES_REQUESTED'",
        "waits": personwaits.WAITS,
        "follows": mergerules.FACT,
        "base": "p.base",
        "hold": hold,
        # the decision on the newest state of the row (`agent_hub.merging.conditions.PULL`, `outdated`), while it counts
        "verdict": f"CASE WHEN {decided} AND d.verdict NOT IN ('unknown', 'ended') THEN d.verdict END",
        "codes": f"CASE WHEN {decided} THEN d.blockers END",
        "rules": f"CASE WHEN {decided} THEN d.rules -> 'rules' END",
        # the checks of GitHub's merge commit once one was written after the facts of the decision
        # (`_merge_check_changed` there)
        "merge_ci": _merge_checks("c.read_at > d.facts_built_at"),
        # those of whatever age, only where the decision names its rule on the checks (`GATED`)
        "merge_known": f"CASE WHEN d.blockers && %(gated)s::text[] THEN {_merge_checks()} END",
        "migrations_unread": "CASE WHEN 'migrations' = ANY(d.blockers) THEN f.facts ->> 'migrations_unread' = 'true'"
        " END",
        # the hub merges for a workgroup with a valid merge account (`agent_hub.automerge.store`, `Link.blocker`)
        "account": f"p.id IS NOT NULL AND NOT {off_at('o', 'p.repo_id', 'p.number')}"
        " AND EXISTS (SELECT 1 FROM hub.auto_merge_release w JOIN hub.credential c ON c.id = w.identity_id"
        " JOIN hub.github_enablement e ON e.identity_id = c.id AND e.wg_id = w.wg_id"
        " WHERE w.wg_id = l.wg_id AND w.enabled AND c.kind = 'github' AND c.owner_kind = 'org'"
        " AND c.owner_id = n.org_id)",
        # the coordinator's state of the pull request at this head: the task's own one or one of its `others`
        "late": "(SELECT coalesce(s.state ->> 'late', s.state ->> 'repeats') FROM hub.task_mode m"
        " CROSS JOIN LATERAL (SELECT m.driver_state AS state"
        " UNION ALL SELECT m.driver_state -> 'others' -> (r.full_name || '#' || p.number)) s"
        " WHERE m.task_id = k.task AND m.mode = 'coordinator' AND m.state = 'on'"
        " AND coalesce(s.state ->> 'late', s.state ->> 'repeats') IS NOT NULL"
        " AND s.state ->> 'repo' = r.full_name AND s.state ->> 'number' = p.number::text"
        " AND s.state ->> 'head' = p.head_sha LIMIT 1)",
        "ordered": "CASE WHEN d.verdict = 'person' AND d.rules ->> 'stage' = 'feature' THEN"
        f" {orders.COVERING.format(link='l', task='t')} IS NOT NULL END",
        "attempt": "(SELECT coalesce(m.reason, m.state) FROM hub.auto_merge_state m WHERE m.wg_id = l.wg_id"
        " AND m.epoch = l.epoch AND m.tag = l.tag AND m.head_sha = p.head_sha)",
        "outside_head": "u.head_sha",
        # the review of the head itself, else the one carried over to it (ADR-2930)
        "outside_review1": outside.BLOCKERS_1.replace("p.", "u."),
        "outside_review2": outside.BLOCKERS_2.replace("p.", "u."),
        "outside_facts": "u.facts",
        "outside_earlier": f"(SELECT {holds.OUTSIDE} FROM (SELECT u.facts, u.org_id, u.repo) p)",
        "outside_waits": personwaits.WAITS.replace("p.id", "u.id"),
        "outside_hold": "CASE WHEN u.merge_head = u.head_sha AND u.merge_base = u.facts ->> 'base_ref'"
        " THEN u.merge_failure END",
        "outside_request": _outside_request("state"),
        "outside_blockers": _outside_request("blockers"),
        # the row just changed, and the hub found the head ready before (`_settled`)
        "ready_before": "CASE WHEN p.changed_at > %(settling)s AND a.reason = ANY(%(kept)s)"
        " THEN d.ready_sha = p.head_sha END",
        "last_verdict": "d.verdict",
        "link_older": "l.created_at <= a.updated_at",
        "stored": "a.reason",
        "need": "a.need",
        "failed": "t.state = 'failed'",
    }


def _query() -> str:
    """The statement: for each task its next `LINKS` links after a place (`_START`), the newest first, and one more,
    which says that there is a next page."""
    from agent_hub.pulls import review_source  # noqa: PLC0415 - the pulls area reaches this package

    columns = ", ".join(f"{expression} AS {name}" for name, expression in _columns().items())
    return (
        "SELECT k.task, x.* FROM unnest(%(tasks)s::uuid[], %(ats)s::timestamptz[], %(epochs)s::integer[],"
        " %(tags)s::text[]) AS k(task, at, epoch, tag) JOIN hub.task t ON t.id = k.task"
        " LEFT JOIN hub.task_attention a ON a.task_id = k.task"
        f" CROSS JOIN LATERAL (SELECT r.coordinated, {columns}"
        " FROM (SELECT wg_id, epoch, tag, created_at FROM hub.pr_link WHERE task_id = k.task AND session_id IS NOT NULL"
        " AND outcome IS NULL AND created_at <= k.at"
        ' AND (created_at < k.at OR (epoch, tag COLLATE "C") > (k.epoch, k.tag COLLATE "C"))'
        # a literal bound: the planner sees it also in a generic plan
        f' ORDER BY created_at DESC, epoch, tag COLLATE "C" LIMIT {LINKS + 1}) l'
        " LEFT JOIN hub.pr_link_pull n ON n.wg_id = l.wg_id AND n.epoch = l.epoch AND n.tag = l.tag"
        " LEFT JOIN hub.core_repo r ON r.org_id = n.org_id AND r.full_name = n.repo AND r.unlisted_at IS NULL"
        " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = n.number"
        " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
        " AND d.head_sha = p.head_sha"
        " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
        " LEFT JOIN hub.pull_record_pull u ON %(outside)s AND r.id IS NULL AND u.org_id = n.org_id AND u.repo = n.repo"
        " AND u.number = n.number"
        f"{review_source.join()}) x"
    )


def _attempt(reason: str | None) -> str | None:
    """`Pull.attempt` of the reason (or state) of the link's row of `hub.auto_merge_state` for the head."""
    from agent_hub.automerge import conditions  # noqa: PLC0415 - the automerge area reaches this package

    if reason in ("refused", "stopped", *conditions.HAND_OVER):
        return GAVE_UP
    return LINK_HOLDS if reason in ("approvals", "named_checks", "quiet_time") else None


def _hub_merges(row: Mapping[str, Any]) -> bool:
    """The hub merges a head with the verdict of the row by itself (module docstring)."""
    from agent_hub.automerge import selfmerge  # noqa: PLC0415 - the automerge area reaches this package

    return bool(row["account"]) and (selfmerge.on() if row["verdict"] == "merge" else bool(row["ordered"]))


def _pull(row: Mapping[str, Any]) -> Pull:
    """The `Pull` of a row of the statement."""
    from agent_hub.automerge import mergerules, selfmerge  # noqa: PLC0415 - automerge reaches this package

    if not row["kept"]:
        return Pull(kept=False)
    # a newer check of the merge commit ends the decision
    decided = row["merge_ci"] is None and row["verdict"] is not None
    codes = frozenset(row["codes"] or ()) if decided else frozenset()
    if row["migrations_unread"] and "migrations" in codes:
        codes = codes - {"migrations"} | {"facts"}  # not judged: the hub waits for GitHub's answer
    if decided and row["hold"] in GATES:
        codes |= {GATES[row["hold"]]}  # it may be newer than the decision
    merge_known = {row["merge_known"]} if row["merge_known"] and codes & GATED else set()
    rules = row["rules"] if decided and isinstance(row["rules"], list) else []
    return Pull(
        draft=bool(row["draft"]),
        conflict=bool(row["conflict"]),
        ci=row["ci"] or "none",
        merge_ci=row["merge_ci"],
        release=bool(row["release"]),
        coordinated=bool(row["coordinated"]),
        merge_ready=bool(row["merge_ready"]),
        review1=row["review1"],
        review2=row["review2"],
        blockers=int(row["blockers"] or 0),
        changes_requested=bool(row["changes"]),
        waits=bool(row["waits"]),
        verdict=row["verdict"] if decided else None,
        codes=codes,
        words=frozenset(
            str(word)
            for code, _outcome, word in rules
            if code in codes & CHECK_CODES and (word != "failure" or code not in GATED)
        )
        | merge_known,
        hub_merges=row["hold"] != NO_EXECUTOR and _hub_merges(row),
        attempt=_attempt(row["attempt"]),
        review2_after=selfmerge.review2_after({mergerules.KEY: row["follows"]}, str(row["base"])),
        late=row["late"],
    )


def _outside(row: Mapping[str, Any]) -> Outside:
    """The `Outside` of a row of the statement."""
    results = [
        None if blockers is None else (DEFECTS if blockers else CLEAN)
        for blockers in (row["outside_review1"], row["outside_review2"])
    ]
    facts = row["outside_facts"]
    return Outside(
        head=str(row["outside_head"]),
        review1=results[0],
        review2=results[1],
        facts=facts if isinstance(facts, Mapping) else None,
        hold=row["outside_hold"],
        request=row["outside_request"],
        blockers=frozenset(row["outside_blockers"] or ()),
        earlier_open=bool(row["outside_earlier"]),
        waits=bool(row["outside_waits"]),
    )


def _code(row: Mapping[str, Any], *, alone: bool) -> str:
    """What the pull request of a row of the statement lacks."""
    if row["outside_head"] is not None:
        return lack_outside(_outside(row))
    return _settled(lack(_pull(row)), row, alone=alone)


def lacks_sent(
    connection: Connection,
    task_ids: Sequence[UUID],
    now: datetime,
    *,
    every: bool = False,
    known: Mapping[UUID, str] | None = None,
) -> Callable[[], dict[UUID, str]]:
    """What the open pull requests of each task lack (`furthest`), by task; a task without an open one is left out. One
    statement for all of them, sent now, its answer read by the returned function
    (`agent_hub.attention.store.read_inputs_all`), which reads the next `LINKS` links of the tasks that have more, a
    statement a page, until all are read, a late start is found (nothing else is further from its merge) or, unless
    `every`, `PAGES` were read. Of a task with still more, `known` is what a read of every link just found; without it
    what the record says holds (`_said`, module docstring)."""
    if not task_ids:
        return dict
    from agent_hub.automerge import review_columns  # noqa: PLC0415 - the automerge area reaches this package
    from agent_hub.pulls import derive as pulls_derive  # noqa: PLC0415 - as above
    from agent_hub.pulls import review_source  # noqa: PLC0415 - as above
    from agent_hub.records import outside  # noqa: PLC0415 - as above

    query = _query()
    names = ("coordinated", *_columns())
    params = {
        "settling": now - SETTLES,
        "failure": sorted(pulls_derive.FAILURE),
        "gated": sorted(GATED),
        "stale": list(STALE),
        "kept": [MERGE[1], HUB_MERGE],
        "outside": outside.kept(),
        **review_source.params(review_columns.records()),
    }

    def send(places: Mapping[UUID, tuple[datetime, int, str]]) -> Any:
        ats, epochs, tags = zip(*places.values(), strict=True)
        after = {"tasks": list(places), "ats": list(ats), "epochs": list(epochs), "tags": list(tags)}
        return connection.execute(query, {**after, **params})

    connection.execute(NO_JIT)
    sent = send(dict.fromkeys(task_ids, _START))

    def answer() -> dict[UUID, str]:
        found: dict[UUID, str] = {}
        said: dict[UUID, str | None] = {}
        page, rows = 1, sent.fetchall()
        while True:
            links = Counter(cast(UUID, task) for task, *_rest in rows)
            places: dict[UUID, tuple[datetime, int, str]] = {}
            for task, *values in rows:
                row = dict(zip(names, values, strict=True))
                said[task] = _said(row)
                places[task] = _later(places.get(task), (row["created_at"], row["epoch"], row["tag"]))
                if row["state"] in ("merged", "closed"):
                    continue
                code = _code(row, alone=page == 1 and links[task] == 1)
                found[task] = min(found.get(task, code), code, key=ORDER.__getitem__)
            more = {
                task: place
                for task, place in places.items()
                if links[task] > LINKS and found.get(task) not in PULL_LATE
            }
            if not more:
                return found
            if page >= PAGES and not every:
                for task in more:
                    last = (known or {}).get(task) or said[task]
                    if last in RESTS and task not in found:
                        continue  # every one of them ended
                    last = last if last in ORDER else UNREAD
                    found[task] = min(found.get(task, last), last, key=ORDER.__getitem__)
                return found
            page += 1
            rows = send(more).fetchall()

    return answer


def _later(one: tuple[datetime, int, str] | None, other: tuple[datetime, int, str]) -> tuple[datetime, int, str]:
    """The later of two places in the order of the statement: the older link, then the higher epoch and tag."""
    if one is None or other[0] < one[0] or (other[0] == one[0] and other[1:] > one[1:]):
        return other
    return one
