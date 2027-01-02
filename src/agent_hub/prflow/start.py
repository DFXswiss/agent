"""What the start of the light checks on a clean Review 1 record needs, and no more
(docs/platform/pull-request-records.md, "What follows a record instead of a comment").

Every other step of the flow is decided on fresh facts of the head (`facts.FactsAssessor`, `hubfacts.fresh`): none older
than the reader's newest change, none while the reader has no budget. The start cannot wait for them. The record's own
review row is such a change, the build that follows it waits behind the builds of other pull requests and for GitHub's
budget, and on 2026-12-24 six heads with a clean Review 1 got no start for up to twenty minutes. The start is decided
on what cannot go out of date, or on rows the hub always holds:

- the head and the base, no conflict, and that no light check of the head ran (`store.Pull.light_seen`): the reader's
  own rows, as before;
- the clean Review 1 of exactly the head: the review columns, which the record itself writes; the pull request with the
  results of a measuring run needs none (`measured`), one no task leads waits for none (`unled`), and a head whose
  whole change is result rows of test runs is owed none (`agent_hub.pulls.result_rows`, by kept facts of that head
  whose build did not fail);
- that the pull request is no fork's: GitHub fixes the head repository when a pull request is opened, so kept facts of
  any of its heads answer it, whatever their age. Without any the hub does not know it and starts nothing;
- that the base requires light checks: kept facts of exactly the head say whether they were missing; facts of an earlier
  head, whose checks ran, only name what the trusted lifecycle requires;
- a person's hold as the kept facts name it, until the record of the head is newer (`review_columns.released`).

Two limits follow: a hold set after the kept facts were built is not known, and neither is a run started by hand after
them in a repository whose light workflows `light.RUNS` does not name, whose light checks may then run twice.

What the hub could not read is unknown (`light` `unreadable`), never "no start belongs": facts whose build could not
read the checks or the workflow runs (`hubfacts.LIGHT_UNREAD`, `checks_read`), and facts of an earlier head without the
trusted configuration. An unknown head gets no start on a guess, a start planned before waits for the next pass instead
of ending `stale`, and the question of `overdue` follows.

`StartAssessor` answers the fresh assessment where there is one, else this narrower one (`kept`). It allows neither
Ready nor the merge and approves nothing, and only the start uses it: the record's transaction and the passes, which
plan it (`jobs`), and the job that carries it out (`dispatch`).

`overdue`: a head with a clean Review 1 record that got no start within `START_SECONDS` of the moment a start became
possible is an error. It is recorded once per head and open cycle as the question `ask` with the reason
`light_not_started`, which the view of the intents shows (`GET /v1/orgs/{org}/pr-intents`), and logged as an error. The
start still follows while the hub can send it (`store.LIVE_WINDOW`). The moment is the latest of the record, the planned
start, the last reopening, and the last pass that saw no start belong to the head (`BLOCKED`: a hold, a conflict, light
checks that are not missing). A start counts as carried out as `store.read_done` counts it, once it is claimed: its call
may have been sent, and a run that never comes is the planner's `ci_recover`. One that was refused, failed or ended
`stale` was not carried out; one that surely never left the hub is planned again, and so is, a few times, one GitHub
refused for its rate limit before it accepted any request of it (`dispatch`, "A lost start is planned again"). Once
every attempt was lost, the question `ci_lost` follows on the kept facts too (`plan.record_dispatch`), also for a head
without a record. The pull request with the results of a measuring run has no record: its time runs from the end of the
run or the last move of its head (`_MEASURED`). Before, a start of it that never came was reported nowhere
(DFXswiss/wallet-api#398, 2026-12-30).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge import holds, hubfacts, review_columns
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light
from agent_hub.mergepolicy import inputs
from agent_hub.pulls import result_rows
from agent_hub.records.lists import DECIDING

from . import facts, measured, plan, routes, unled
from .plan import Assessment, Intent, LightState
from .store import Pull

START_SECONDS = 120
"""How long a head may stay without a start once one is possible before that is an error."""
NOT_STARTED = "light_not_started"
"""The reason of the question `overdue` records."""
BLOCKED: dict[tuple[UUID, int, str], datetime] = {}
"""The last pass that saw no start belong to a head, by repository, number and head; only the last `START_SECONDS`
(`forget`). It lives in this process: after a restart the time runs from the hub's rows alone."""
_COLUMNS = slice(13, 13 + review_columns.COUNT)
"""The review columns in a row of `facts._FACTS_RECORDED`."""
_MOMENT = (
    "SELECT GREATEST(x.at, s.planned_at, (SELECT max(c.at) FROM hub.core_pull_change c WHERE c.repo_id = x.repo_id"
    " AND c.number = x.number AND c.kind = 'reopened')), COALESCE(s.sent, false),"
    " (SELECT (f.facts ->> 'fork')::boolean FROM hub.core_pull_facts f WHERE f.repo_id = x.repo_id"
    " AND f.number = x.number)"
    " {since} CROSS JOIN LATERAL ("
    "SELECT max(i.recorded_at) FILTER (WHERE i.kind = 'ci_dispatch') AS planned_at, bool_or("
    "EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key"
    " AND r.outcome NOT IN ('claimed', 'done'))) AS sent"
    " FROM hub.core_pull_intent i WHERE i.repo_id = x.repo_id AND i.number = x.number AND i.head_sha = x.head_sha"
    " AND i.kind IN ('ci_dispatch', 'ci_recover') AND (i.detail ->> 'records') = 'true'"
    " AND COALESCE(i.detail ->> 'cycle', '0') = %s) s"
    " WHERE x.repo_id = %s AND x.number = %s AND x.head_sha = %s"
)
"""When a start of a head became possible by the hub's rows, whether the hub carried one out in the open cycle, and
whether the pull request is a fork's (module docstring). `since` is the FROM clause of the head and of the time `at` it
runs from."""
_STARTED = (
    _MOMENT.format(since="FROM hub.pull_record x JOIN hub.core_review v ON v.record_id = x.id")
    + " AND x.run = 1 AND v.result = 'no_defect' AND "
    + DECIDING
)
"""`_MOMENT` of the clean Review 1 record of the head: at most one, the review of the head or the one carried over to it
(`records.lists.DECIDING`), each part by its key."""
_MEASURED = _MOMENT.format(
    since="FROM (SELECT p.repo_id, p.number, p.head_sha, GREATEST("
    "(SELECT max(m.ended_at) FROM hub.measuring_run m WHERE m.repo_id = p.repo_id AND m.number = p.number"
    " AND m.commit_sha = p.head_sha),"
    " (SELECT max(h.at) FROM hub.core_pull_change h WHERE h.repo_id = p.repo_id AND h.number = p.number"
    " AND h.kind = 'head')) AS at FROM hub.core_pull p) x"
)
"""`_MOMENT` of a pull request with the results of a measuring run, which has no record (`measured`): from the end of
the run, or from the last move of the head, since the hub writes a newer commit into it when it conflicts. By the
indexes `measuring_run_pull` and `core_pull_change_head`."""


def _light(row: Any, found: Mapping[str, Any], pull: Pull) -> LightState:
    """The light checks of the head as the start may know them (module docstring): `pending` where nothing is to be
    started, a run was seen or the facts of exactly the head say that none is missing; `unreadable` for unknown."""
    if pull.light_seen:
        return "pending"
    if row[1] == row[0]:
        if found.get("light_missing") is True:
            return "missing"
        return "unreadable" if row[10] is not True or found.get(hubfacts.LIGHT_UNREAD) is True else "pending"
    policy = found.get(inputs.KEY)
    config = policy.get("config") if isinstance(policy, Mapping) else None
    if not isinstance(config, Mapping):
        return "unreadable"
    try:
        required, _names = checks.required_lifecycle(config, pull.view.base, frozenset(pull.view.labels))
    except (KeyError, TypeError):  # a kept configuration out of form is unread
        return "unreadable"
    return "missing" if required else "not_required"


def kept(connection: Any, pull: Pull) -> Assessment | None:
    """The assessment for the start on the kept facts of the pull request, whatever their age (module docstring); None
    without facts of it for the base the view names, or while they do not say that it is no fork's."""
    row = connection.execute(facts._FACTS_RECORDED, (pull.repo_id, pull.view.number)).fetchone()
    if row is None or row[facts._IN_SCOPE] is not True or not isinstance(row[2], Mapping):
        return None
    found = row[2]
    if found.get("fork") is not False or row[12] != pull.view.base:
        return None
    columns = row[_COLUMNS]
    first, second = review_columns.words(columns)
    if row[1] == row[0] and row[3] is None and found.get(result_rows.KEY) is True:
        # a head of result rows alone is owed no review (`result_rows`); a record that names a defect still holds.
        # Only by a build that did not fail, as `result_rows.KEPT` asks: after a failed build the row keeps the facts
        # of the build before, which say nothing of what the head changes now
        first = first if first == "defects" else "clean"
        second = second if second == "defects" else "clean"
    held = found.get("draft_hold") == "held" and not review_columns.released(found.get(review_columns.HELD_AT), columns)
    found_now = Assessment(
        head_sha=str(row[0]),
        review1=facts._review(first),
        review2=facts._review(second),
        light=_light(row, found, pull),
        ready_allowed=False,
        merge_allowed=False,
        holds=("draft_hold:held",) if held else (),
        unchanged=row[facts._IN_SCOPE + 1] is True or (row[1] == row[0] and found.get(holds.NO_CHANGE_YET) is True),
    )
    # the facts say that it is no fork's, also where the view does not know it yet
    return _own(replace(pull, view=replace(pull.view, fork=False)), found_now)


def _own(pull: Pull, found: Assessment) -> Assessment:
    """The assessment as it is, without the reviews for the results of a measuring run (`measured`) and without the
    wait for Review 1 for a pull request no task leads (`unled`)."""
    if pull.measured:
        return measured.assessed(found)
    return unled.assessed(pull.view, found) if pull.unled else found


def settled(pull: Pull, found: Assessment) -> Assessment:
    """A fresh assessment as the start reads it: its light checks are unknown where the build could not read them,
    unless the reader's own rows show a run."""
    return found if found.light_read or pull.light_seen else replace(found, light="unreadable")


@dataclass(frozen=True)
class StartAssessor:
    """The assessor of the start of the light checks (module docstring), only while the review records decide; None
    while they are unknown, so the start waits for a later pass."""

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        fresh = facts.FactsAssessor(records=True).assess(connection, pull)
        found = kept(connection, pull) if fresh is None else settled(pull, _own(pull, fresh))
        return None if found is None or found.light == "unreadable" else found


def on_kept(connection: Any, pull: Pull) -> tuple[Pull, Assessment | None]:
    """`kept` with the pull request it is of: an assessment on kept facts exists only for a head of the repository's
    own, so a view that counts as a fork's only because the facts are of an earlier head is corrected."""
    found = kept(connection, pull)
    return (pull if found is None else replace(pull, view=replace(pull.view, fork=False))), found


def forget(now: datetime) -> None:
    """Drop the entries of `BLOCKED` that no longer move the moment of any head."""
    for key in [key for key, at in BLOCKED.items() if now - at >= timedelta(seconds=START_SECONDS)]:
        del BLOCKED[key]


def _belongs(pull: Pull, chain: routes.Chain, found: Assessment | None) -> bool:
    """Whether a start belongs to the head: not to a run that was seen, a hold, a conflict, a head without a
    change, light checks the assessment says are not missing, another route than the ordinary one, or a repository whose
    light checks the platform runs itself (`light.PLATFORM`). Unknown facts (no assessment, `unreadable`) say
    nothing against it."""
    view = pull.view
    if view.tied or view.state != "open" or view.conflict or pull.light_seen or light.platform_runs(view.repo):
        return False
    if found is not None and (
        found.unchanged or found.review1 != "clean" or found.light not in ("missing", "unreadable") or bool(found.holds)
    ):
        return False
    step = routes.classify(chain, head_ref=view.head_ref, base=view.base, fork=False)
    return step.kind == "ordinary" and not chain.is_long_lived(view.head_ref)


def overdue(connection: Any, pull: Pull, chain: routes.Chain, found: Assessment | None, now: datetime) -> Intent | None:
    """The question of a head whose clean Review 1 record, or whose measuring run, brought no start in time (module
    docstring); None where no start belongs (`_belongs`), which is kept in `BLOCKED`, and for a fork's head."""
    view = pull.view
    head = (pull.repo_id, view.number, view.head_sha)
    if not _belongs(pull, chain, found):
        BLOCKED[head] = now
        return None
    row = connection.execute(_MEASURED if pull.measured else _STARTED, (str(view.cycle), *head)).fetchone()
    if row is None or row[1] or row[2] is True:
        return None
    possible = max(row[0], BLOCKED.get(head, row[0]))
    if now - possible < timedelta(seconds=START_SECONDS):
        return None
    key = plan.intent_key(view.repo, view.number, view.head_sha, "ask", f"{NOT_STARTED}{plan.cycle_attempt(view)}")
    return Intent("ask", key, view.head_sha, {"reason": NOT_STARTED, "cycle": str(view.cycle)})
