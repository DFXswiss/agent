"""The hub's assessor of the merge executor (ADR-1688): the merge assessment of ADR-1658 behind the executor's seam
`agent_hub.merging.policy.Assessor` of ADR-1660.

- `version`: the trusted policy version a merge request is pinned to (`VERSION`): a hash of the assessment's contract,
  of `ENGINE` and of the approval policy the hub ships (`agent_hub.automerge.rules.policy.SHIPPED`). It reads nothing,
  so it answers within the request that pins it (ADR-1191). A change of any of them changes the version, and the
  executor refuses a request pinned to another one (`policy_changed`).
- `assess`: the executor's job (never a request) reads, in one statement by the request's key, the request's origin,
  the pull request as the hub's reader keeps it (`hub.core_pull`, `hub.core_repo`) and the kept facts of its head
  (`hub.core_pull_facts`) with the inputs of `agent_hub.mergepolicy.inputs`; it takes the facts only while they are
  fresh and name GitHub's merge state (`hubfacts.decidable`) and assesses exactly the pinned head (`assess.assess`).
  While the switch `finding_classes` is on, the same statement also counts the merge blockers of the review records at
  the head it reads (`HEAD_BLOCKERS`), a condition of the assessment (ADR-2294); no record of that head is an unknown
  count, which holds the merge. While the switch `records_decide` is on, Review 1 and Review 2 come from the pull
  request's review columns, which only review records set then (`agent_hub.automerge.review_columns`); the request's
  pull request is always one of a listed coordinated repository (`_ROW`), the switch's scope. Each state of the two
  switches has its one statement (`row_statement`); with both off it is exactly the one from before both.
- The request passes only when the assessment names the pinned head and its verdict is `merge`, or `person` for a
  request of a person (`origin` `api`: the person's own order through the Agent, under a grant that covers the base,
  which the executor checks again; `release`: the person's release approval, only into `main` from `staging`,
  ADR-1821 section 5). A request of the hub's automatic paths passes only with `merge`; a merge order
  (`origin` `merge_order`) lifts the class as ADR-1433 says, and while the switch `hub_self_merge` is on no request into
  an allowed base needs a class and a missing Review 2 follows the merge where the owner decided so
  (`agent_hub.automerge.selfmerge`); a merge blocker recorded at the head holds every one. The method is the one the
  facts allow (`conditions.method_of`). Everything else is refused with the first failing rule as the reason.
- A request of the origin `OUTSIDE` (a pull request outside the core repositories, switch `pull_records_outside_hub`)
  is assessed by the same `assess.assess` on the hub's own build of its row of `hub.pull_record_pull`
  (`agent_hub.records.outside_merge.assessed`), with the workgroup's kept criteria checked first as here; it has no
  stored decision.
- The stored decision (ADR-2363): while the switches `records_decide` and `e93_agent_db_authority` are both on, the
  assessor keeps its read by the request's key (the origin and the pull request's key) and the check of the workgroup's
  kept constraints, and then takes the verdict from the stored decision of the pull request, decided and stored in the
  same transaction (`agent_hub.evaluation.decide.decided`, which carries the freeze as well) instead of assessing on
  its own (`HubAssessor._decided`, `judged`). It passes when the decision names the pinned head and its verdict is
  `merge`, or `person` for a person's request, or `person` in the feature stage for a merge order (`admitted`): the
  decision is taken without an origin, and an order changes only the authorization of the feature stage. Grant, scope,
  pin, origin and the workgroup's kept constraints stay checks of the request. A decision that a computation of newer
  inputs superseded is never passed on: it waits as `facts_pending`; a frozen organization answers `frozen`, which the
  executor requeues (`held`). Off, the assessor is as before.
- `install`: the hub's start puts the assessor in place (`agent_hub.app`) when it runs its jobs and the switch
  `merge_executor` is on; the writer stays as it is - the executor's job sets the writer on the shared provider
  (`agent_hub.merging.jobs.wire`, the one App of DFX Agent as the owner decided it on 2026-12-19, ADR-1660 section 7).
- ADR-1316 D-7: the workgroup's merge criteria, separate duties and protected branches hold for the hub's merges as
  they are, never replaced by weaker ones. While the owner's switch `merge_criteria_hub` is off, every request fails on
  `merge_criteria`, of every stage. With it on, the request passes only when the workgroup's own constraints, as the
  hub keeps them, hold (`HubAssessor.criteria`); without kept constraints (`no_kept_criteria`, the default) it still
  fails on `merge_criteria`: the hub's own conditions never stand for them. The hub's check is
  `agent_hub.mergepolicy.constraints.KeptCriteria` (`WORKGROUP_CRITERIA`), the constraints that holders of the
  workgroup key published for the newest settings event (ADR-1660 amendment of 2026-12-19); `install` binds it to the
  hub's clock, and the executor runs it in `HubAssessor.assess` right before every write under its lease.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from agent_hub.automerge import holds, hubfacts, review_columns, selfmerge
from agent_hub.automerge.conditions import NOT_ADMIN, Conditions
from agent_hub.automerge.rules import policy as approval
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.jobs import wake
from agent_hub.mergepolicy import contract
from agent_hub.mergepolicy.assess import Inputs, assess
from agent_hub.mergepolicy.constraints import UNREAD, KeptCriteria
from agent_hub.mergepolicy.inputs import KEY
from agent_hub.merging import policy
from agent_hub.merging.policy import FACTS_PENDING, FROZEN, OUTSIDE, Assessment, Generation, Pinned
from agent_hub.pulls import frames
from agent_hub.pulls.review_source import HOLD_JOB

if TYPE_CHECKING:
    from agent_hub.evaluation.decide import Decision

ENGINE = "11"
"""The revision of the assessment's rules: raise it in the change that changes what a verdict means (8: a head that adds
nothing to its base is never merged, `agent_hub.automerge.holds`; 9: rules documents change alone and with the release
of an admin of the repository, `agent_hub.automerge.rulesrelease`; 10: a head whose whole change is result rows of test
runs and that has no review record has no unknown count of merge blockers,
`agent_hub.mergepolicy.assess._open_blockers`; 11: on a release path only the release automation's own pull request is
not asked for the two conditions of revision 9, and a release counts for its push and base alone)."""
PERSON = "api"
"""The origin of a person's own request (`agent_hub.merging.requests.create`)."""
ORDER = "merge_order"
RELEASE, RELEASE_STAGE = "release", "release_main"
"""The origin of the merge request a release approval orders and the one stage it passes in (ADR-1821 section 5): the
approval is the person's order, so the verdict `person` passes as for `api`; the executor checks the approval itself
again (`agent_hub.release.gate.check_merge`)."""
CRITERIA = "merge_criteria"
"""The reason of a request whose workgroup's merge constraints do not hold or are not kept on the hub, and of every
request while the owner's switch `merge_criteria_hub` is off (`HubAssessor.assess`)."""
Criteria = Callable[[Any, Pinned], str | None]
"""The check of the workgroup's own merge constraints for a request (ADR-1316 D-7): None when they hold, else the
reason; it never answers None for constraints it does not know."""


def no_kept_criteria(connection: Any, request: Pinned) -> str | None:
    """The default check: the hub keeps no workgroup constraints, so none is known to hold (module docstring)."""
    return CRITERIA


WORKGROUP_CRITERIA: Criteria = KeptCriteria()
"""The check `install` gives the hub's assessor: the constraints the hub keeps of every workgroup (`KeptCriteria`,
bound to the hub's clock by `install`); `no_kept_criteria` stays the fail-closed default of `HubAssessor`."""


def keeps_criteria() -> bool:
    """Whether the hub checks the workgroups' own constraints (`WORKGROUP_CRITERIA` is not the default): every
    process knows it alike, so the hub hands nothing to its executor that the default would refuse anyway."""
    return WORKGROUP_CRITERIA is not no_kept_criteria


def _version() -> str:
    text = json.dumps(
        {"schema": contract.SCHEMA, "engine": ENGINE, "policy": approval.SHIPPED}, sort_keys=True, separators=(",", ":")
    )
    return "mp-" + hashlib.sha256(text.encode()).hexdigest()


VERSION = _version()
"""The trusted policy version of this hub (module docstring)."""

_COLUMNS = (
    "SELECT m.origin, r.default_branch, p.head, p.head_sha, f.head_sha, " + holds.FACTS + ", f.checks_read, f.failure,"
    " f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number"
)
_FROM = (
    " FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE m.id = %s"
)
_ROW = _COLUMNS + _FROM
"""The request, its pull request and the kept facts of its head, by the request's key (module docstring); the statement
while the switches `records_decide` and `finding_classes` are off, exactly the one from before both."""
_ROW_RECORDED = _COLUMNS + ", " + review_columns.COLUMNS + _FROM
"""`_ROW` with the review columns of the pull request as its last columns (`review_columns.COLUMNS`), read only while
the switch `records_decide` is on and `finding_classes` off."""
HEAD_BLOCKERS = (
    "(SELECT sum(b.blockers) FROM hub.pull_record b WHERE b.repo_id = p.repo_id AND b.number = p.number"
    " AND b.head_sha = p.head_sha AND b.kind IN ('review', 'carried_review'))"
)
"""The merge blockers of the review records of runs 1 and 2 at exactly the head the same statement reads (`p.head_sha`),
counted in that statement (ADR-2294 point 5 as amended by #2383): at most four rows of the index `pull_record_head` by
its first four columns, those of the head's own reviews and of the reviews carried over to it, which have no merge
blocker (ADR-2930). NULL while no review record of that head exists: the count is unknown, and unknown never counts as
met (`assess._with_blockers`). It never reads the kept column `hub.core_pull.open_blockers`, which keeps the count of
the newest record's head and is not reset when the head moves."""
_ROW_BLOCKERS = _COLUMNS + ", " + HEAD_BLOCKERS + _FROM
"""`_ROW` with the merge blockers of the head (`HEAD_BLOCKERS`) as its last column (`OPEN_BLOCKERS`), read only while
the switch `finding_classes` is on and `records_decide` off (ADR-2294)."""
_ROW_RECORDED_BLOCKERS = _COLUMNS + ", " + HEAD_BLOCKERS + ", " + review_columns.COLUMNS + _FROM
"""`_ROW` with the merge blockers of the head and then the review columns, read only while both switches are on."""
OPEN_BLOCKERS = 16
"""The index of the merge blockers of the head (`HEAD_BLOCKERS`) in the statements of the switch `finding_classes`."""
REVIEWS = 16
"""The index of the first review column while `finding_classes` is off; one further on while it is on (`reviews_at`)."""


def row_statement(*, classes: bool, records: bool) -> str:
    """The executor's one statement for the two switches (`classes`: `finding_classes`, `records`: `records_decide`):
    both off, exactly the one from before both."""
    if records:
        return _ROW_RECORDED_BLOCKERS if classes else _ROW_RECORDED
    return _ROW_BLOCKERS if classes else _ROW


def reviews_at(classes: bool) -> int:
    """The index of the first review column in the statement of the switches (`row_statement`)."""
    return REVIEWS + 1 if classes else REVIEWS


def generation_of(row: tuple[Any, ...]) -> Generation | None:
    """The generation of the kept facts the read `row` holds (`row_statement`: `built_at`, `source_read_at`), None
    without a build: the executor writes only on exactly them (`agent_hub.merging.executor._facts_moved`)."""
    return None if row[8] is None or row[9] is None else (row[8], row[9])


def _policy() -> approval.Policy | None:
    try:
        return approval.load()
    except ValueError:
        return None


def failing(found: contract.Assessment) -> tuple[str, ...]:
    """The codes of every rule of the assessment that fails or did not read, in the order of its stage: the first is
    `first_failing`, the request's reason as before; the rest are the further blockers a person is shown (ADR-1822)."""
    return tuple(rule.code for rule in found.rules if rule.outcome in ("fail", "unknown"))


def follows(found: contract.Assessment) -> bool:
    """Whether Review 2 is not there yet and follows the merge (`assess._feature_rules`)."""
    return any(rule.code == "review2" and rule.outcome == "not_applicable" for rule in found.rules)


AUTHORS = ("from_admin", "from_owner")
"""The words of the provenance that say the hub may merge the pull request by itself whatever its author's role
(`assess._provenance`): an admin's, or a person's whose pull requests the hub merges at once."""


def withheld(verdict: str, from_admin: bool) -> str:
    """The reason of a request without a failing rule that does not pass: `not_admin` for the hub's own merge of a pull
    request of no admin (`agent_hub.automerge.admins`), else the verdict."""
    return NOT_ADMIN if verdict == "person" and not from_admin else verdict


def _from_admin(decision: Decision) -> bool:
    """Whether the stored decision found the pull request to be an admin's (`tree.stored`); true for a decision without
    that entry - another stage than a feature branch -, whose reason stays its verdict."""
    rules = (decision.rules or {}).get("rules") or ()
    return not any(rule[0] == NOT_ADMIN and rule[1] != "pass" for rule in rules)


def passes(found: contract.Assessment, request: Pinned, origin: str) -> bool:
    """Whether the request may be written on the assessment (module docstring)."""
    if found.head_sha != request.head_sha:
        return False
    ordered = origin == PERSON or (origin == RELEASE and found.stage == RELEASE_STAGE)
    return found.verdict == "merge" or (found.verdict == "person" and ordered)


def _blockers(row: tuple[Any, ...]) -> int | None:
    """The merge blockers of the head (`OPEN_BLOCKERS`, `HEAD_BLOCKERS`); None when the row does not carry them or no
    review record of the head exists (NULL), which the assessment reads as unknown."""
    found = row[OPEN_BLOCKERS] if len(row) > OPEN_BLOCKERS else None
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def inputs_of(
    row: tuple[Any, ...],
    request: Pinned,
    now: datetime,
    *,
    classes: bool = False,
    records: bool = False,
    shown: bool = False,
) -> tuple[Inputs, str]:
    """The assessment's inputs of the read row and the request's origin; `classes` is the switch `finding_classes`
    (ADR-2294), which adds the open merge blockers of the head (`_blockers`) as a condition; with `records`
    (the switch `records_decide`) Review 1 and Review 2 come from the review columns of the row's last
    `review_columns.COUNT` columns (from `reviews_at` on), not from the comments the kept facts were built from
    (`review_columns.reviews_of`), and kept facts of a build without the switch that may carry what only a comment
    decided are not fresh (`hubfacts.fresh` with `records`). The row is that of `row_statement` for the same
    switches. `shown` takes the kept facts of exactly the head whatever their age (`hubfacts.of_head`): only for what
    a page shows with their time (`evaluation.decide.shown_of`), never for a verdict."""
    origin, default, head_ref, pull_head, built_head, facts, checks_read = row[:7]
    reads = (pull_head, built_head, facts, *row[7:14])
    # with the records, facts of a build without the switch that may carry what a comment decided wait for the next
    # and so do facts whose merge state GitHub had not computed: they say neither that the head may be merged nor not
    # and so do facts of a repository whose evidence the build judges without its current version (`hubfacts.evidenced`)
    if shown:
        fresh = hubfacts.of_head(reads, records=records)
    else:
        fresh = hubfacts.decidable(reads, now, records=records, repo=request.repo)
    conditions = Conditions(
        merge_order=origin == ORDER,
        self_merge=selfmerge.on(),
        review2_after=selfmerge.review2_after(facts, request.base),
    )
    found = None
    if fresh:
        kept = hubfacts.Kept(cast(UUID, row[14]), int(row[15]), str(pull_head), dict(facts), bool(checks_read))
        found = hubfacts.facts_of(kept, conditions)
        if records:
            at = reviews_at(classes)
            found = review_columns.reviews_of(found, row[at : at + review_columns.COUNT])
    unread = None if fresh else (str(row[7]) if row[7] is not None else "not_read_yet")
    kept_inputs = facts.get(KEY) if fresh and isinstance(facts, dict) else None
    config = kept_inputs.get("config") if isinstance(kept_inputs, dict) else None
    gate = kept_inputs.get("release_gate") if isinstance(kept_inputs, dict) else None
    return (
        Inputs(
            repo=request.repo,
            number=request.number,
            head_ref=str(head_ref),
            base_ref=request.base,
            default_branch=str(default),
            config=config if isinstance(config, dict) else None,
            policy=_policy(),
            facts=found,
            now=now,
            conditions=conditions,
            unread=unread,
            release_gate=gate if isinstance(gate, str) else None,
            classes=classes,
            open_blockers=_blockers(row) if classes else None,
        ),
        str(origin),
    )


def admitted(decision: Decision, origin: str) -> bool:
    """Whether the stored decision's verdict lets a request of `origin` pass (module docstring): `merge` always;
    `person` for a person's own request, and for a merge order only in the feature stage - there the order lifts the
    class, which is the only difference its origin makes to the assessment (`assess.assess`), and in every other stage
    the verdict of an order is `person` and does not pass, as before; and for an approved release (`RELEASE`) only in
    the stage of a release into `main`."""
    if decision.verdict == "merge":
        return True
    if decision.verdict != "person":
        return False
    return origin == PERSON or (origin, decision.stage) in ((ORDER, "feature"), (RELEASE, RELEASE_STAGE))


def held(decision: Decision, refused: str | None) -> str | None:
    """Why the executor waits instead of judging the decision, None when it judges it: a frozen organization (`FROZEN`
    first) waits in the queue (`policy.FROZEN`, the executor's requeue), first of all, since a requeue is always safe,
    also for a decision that was not stored; a decision whose write stored nothing (`Decision.stored` false) is stale
    and waits like a head without fresh facts (`FACTS_PENDING`); a head not judged for want of fresh facts waits
    (`FACTS_PENDING`) as before, also where the workgroup's kept criteria found none to judge."""
    if decision.blockers[:1] == (FROZEN,):
        return FROZEN
    if not decision.stored or (decision.unread() and refused in (None, UNREAD)):
        return FACTS_PENDING
    return None


def judged(decision: Decision | None, request: Pinned, origin: str, refused: str | None) -> Assessment:
    """The executor's answer on the stored decision of the request's pull request (`HubAssessor` with `decided`), with
    the same reasons as its own assessment: None (the pull request is not open) is `pull_unknown`; a stale decision, a
    freeze and a head without fresh facts wait (`held`); a refusal of the workgroup's kept constraints comes first;
    the request passes only on exactly its head with an admitted verdict (`admitted`), with the decision's method;
    every other case is refused with the first blocker and keeps every blocker. Unknown is never met."""
    if decision is None:
        return Assessment(False, "", VERSION, None, ("pull_unknown",))
    waits = held(decision, refused)
    if waits is not None:
        return Assessment(False, "", VERSION, None, (waits,))
    if refused is not None:
        return Assessment(False, "", VERSION, None, (refused,), blockers=(refused, *decision.blockers))
    if decision.assessed_sha == request.head_sha and admitted(decision, origin):
        owned, after = decision.owned, decision.follows
        return Assessment(True, request.head_sha, VERSION, decision.method, (), owned=owned, follows=after)
    reason = decision.blockers[0] if decision.blockers else withheld(decision.verdict, _from_admin(decision))
    head = decision.assessed_sha if decision.assessed_sha is not None else ""
    return Assessment(False, head, VERSION, None, (reason,), blockers=decision.blockers or (reason,))


class HubAssessor:
    """The merge assessment as the executor's `Assessor` (module docstring)."""

    def __init__(
        self,
        pool: Any,
        clock: Callable[[], datetime],
        *,
        criteria_on_hub: bool = False,
        criteria: Criteria = no_kept_criteria,
        classes: bool = False,
        records: bool = False,
        decided: bool = False,
        switches: Switches | None = None,
    ) -> None:
        if decided and switches is None:
            raise ValueError("the stored decision is read with the hub's switches")
        self.pool = pool
        self.clock = clock
        self.criteria_on_hub = criteria_on_hub
        self.criteria = criteria
        self.classes = classes
        """The switch `finding_classes` (ADR-2294): on, an open merge blocker of the pull request holds the merge."""
        self.records = records
        """The switch `records_decide`: Review 1 and Review 2 from the review columns (`inputs_of`)."""
        self.decided = decided
        """The switches `records_decide` and `e93_agent_db_authority` (ADR-2363): on, the request passes on the stored
        decision of its pull request (`agent_hub.evaluation.decide.decided`), not on an assessment of its own."""
        self.switches = switches
        """The hub's switches the stored decision is taken with (`decided`)."""

    def version(self, connection: Any, repo: str, base: str) -> str | None:
        return VERSION

    def assess(self, request: Pinned) -> Assessment:
        if not self.criteria_on_hub:
            # ADR-1316 D-7: until the owner switched `merge_criteria_hub` on, no request of any stage passes
            # (ADR-1660 section 5)
            return Assessment(False, "", VERSION, None, (CRITERIA,))
        if request.origin == OUTSIDE:
            # a pull request outside the core repositories (switch `pull_records_outside_hub`): the same assessment
            # on the hub's own build of its row, never a stored decision of a core pull request
            from agent_hub.records import outside_merge  # noqa: PLC0415 - the records area imports the merging area

            return outside_merge.assessed(self.pool, request, self.clock(), self.criteria, self.switches)
        return self._decided(request) if self.decided else self._assessed(request)

    def _assessed(self, request: Pinned) -> Assessment:
        """`assess` on the assessment of the request's own read, as before the stored decision (`decided` off)."""
        with self.pool.connection() as connection:
            statement = row_statement(classes=self.classes, records=self.records)
            row = connection.execute(statement, (request.id,)).fetchone()
            refused = None if row is None else self.criteria(connection, request)
        if row is None:
            return Assessment(False, "", VERSION, None, ("pull_unknown",))
        inputs, origin = inputs_of(tuple(row), request, self.clock(), classes=self.classes, records=self.records)
        found = assess(inputs)
        unread = found.verdict == "unknown" and found.first_failing == "facts"
        if unread and refused in (None, UNREAD):
            # no fresh facts of the head yet - also where the workgroup's kept criteria found none to judge: nothing of
            # the head failed, the executor waits for them (FACTS_PENDING; Review 2 of #2043)
            return Assessment(False, "", VERSION, None, (FACTS_PENDING,))
        return replace(self._answer(found, request, origin, refused), generation=generation_of(tuple(row)))

    def _answer(self, found: contract.Assessment, request: Pinned, origin: str, refused: str | None) -> Assessment:
        """The executor's answer on the assessment of fresh facts (`_assessed`)."""
        if refused is not None:
            # the workgroup's own constraints do not hold or are not kept: never replaced by the hub's conditions; the
            # rules of the assessment that fail as well follow it in `blockers`, so a person sees every blocker at once
            # (ADR-1822)
            return Assessment(False, "", VERSION, None, (refused,), blockers=(refused, *failing(found)))
        if passes(found, request, origin):
            owned = found.provenance.get("from_owner") is True  # the merge owner's exemption was lifted
            method = found.provenance.get("merge_method")
            return Assessment(True, request.head_sha, VERSION, method, (), owned=owned, follows=follows(found))
        own = found.stage != "feature" or any(found.provenance.get(name) is True for name in AUTHORS)
        reason = found.first_failing or withheld(found.verdict, own)
        return Assessment(False, found.head_sha or "", VERSION, None, (reason,), blockers=failing(found) or (reason,))

    def _decided(self, request: Pinned) -> Assessment:
        """`assess` on the stored decision (`decided`, ADR-2363): the same read by the request's key names its origin
        and its pull request, the workgroup's kept constraints are checked as before, and the decision of the pull
        request is taken and stored in the same transaction (`agent_hub.evaluation.decide.decided`); `judged` answers
        on it. Its generation is that of the facts in the decision's own read (`Decision.generation`), never of the
        first one: a build kept between the two is what the decision judged, and a pull request without facts at the
        first read would leave a passing answer without a generation, which the executor could not check."""
        from agent_hub.evaluation import decide  # noqa: PLC0415 - the decision imports this module

        switches = self.switches
        if switches is None:  # `__init__` refuses `decided` without them
            raise ValueError("the stored decision is read with the hub's switches")
        with self.pool.connection() as connection, connection.transaction():
            statement = row_statement(classes=self.classes, records=self.records)
            row = connection.execute(statement, (request.id,)).fetchone()
            if row is None:
                return Assessment(False, "", VERSION, None, ("pull_unknown",))
            refused = self.criteria(connection, request)
            decision = decide.decided(connection, cast(UUID, row[14]), int(row[15]), self.clock(), switches)
        if decision is not None and decision.tell is not None:
            # after the commit: the job `evaluation.decide` does not know when the view stored here reaches its age, and
            # learns it first, so no failure of what follows loses that
            decide.stored(decision, self.clock)
            frames.send([decision.tell])  # that job finds this decision stored and tells nobody
            wake(HOLD_JOB)  # nor does it begin the job that stores what holds the merge
        generation = None if decision is None else decision.generation
        return replace(judged(decision, request, str(row[0]), refused), generation=generation)


def install(context: Any) -> bool:
    """Put the assessor in place for the hub's merge executor (module docstring); whether it did."""
    features = context.config.features
    if not features.enabled(MERGE_EXECUTOR):
        return False
    criteria = WORKGROUP_CRITERIA
    if isinstance(criteria, KeptCriteria):
        criteria = criteria.on(context.clock)  # the freshness of the kept facts on the hub's own clock
    assessor = HubAssessor(
        context.pool,
        context.clock,
        criteria_on_hub=features.enabled(MERGE_CRITERIA_HUB),
        criteria=criteria,
        classes=features.enabled(FINDING_CLASSES),
        records=features.enabled(RECORDS_DECIDE),
        decided=features.enabled(RECORDS_DECIDE) and features.enabled(E93_AGENT_DB_AUTHORITY),
        switches=features,
    )
    policy.configure(assessor=assessor, writer_=policy.writer())
    return True


def uninstall() -> None:
    """Restore the fail-closed assessor at the hub's stop (`policy.Unassessed`); the writer stays as it is."""
    policy.configure(writer_=policy.writer())
