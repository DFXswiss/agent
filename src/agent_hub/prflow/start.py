"""What the start of the light checks on a clean Review 1 record needs, and no more (docs/platform/pull-request-records.md,
"What follows a record instead of a comment").

Every other step of the flow is decided on fresh facts of the head (`facts.FactsAssessor`, `hubfacts.fresh`): none older
than the reader's newest change, none while the reader has no budget. The start cannot wait for them. The record's own
review row is such a change, the build that follows it waits behind the builds of other pull requests and for GitHub's
budget, and on 2026-12-24 six heads with a clean Review 1 got no start for up to twenty minutes. The start is decided
on what cannot go out of date, or on rows the hub always holds:

- the head and the base, no conflict, and that no light check of the head ran (`store.Pull.light_seen`): the reader's
  own rows, as before;
- the clean Review 1 of exactly the head: the review columns, which the record itself writes;
- that the pull request is no fork's: GitHub fixes the head repository when a pull request is opened, so kept facts of
  any of its heads answer it, whatever their age. Without any the hub does not know it and starts nothing;
- that the base requires light checks: kept facts of exactly the head say whether they were missing; facts of an earlier
  head, whose checks ran, only name what the trusted lifecycle requires;
- a person's hold as the kept facts name it, until the record of the head is newer (`review_columns.released`).

`StartAssessor` answers the fresh assessment where there is one, else this narrower one (`kept`). It allows neither
Ready nor the merge and approves nothing, and only the start uses it: the record's transaction and the passes, which plan
it (`jobs`), and the job that carries it out (`dispatch`).

`overdue`: a clean Review 1 record older than `START_SECONDS` without a start the hub carried out and without a run is an
error. It is recorded once per head and open cycle as the question `ask` with the reason `light_not_started`, which the
view of the intents shows (`GET /v1/orgs/{org}/pr-intents`), and logged as an error. The start still follows as soon as
the hub can send it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from agent_hub.automerge import review_columns
from agent_hub.coordinator import light
from agent_hub.mergepolicy import inputs

from . import facts, plan, routes
from .plan import Assessment, Intent, LightState
from .store import Pull

START_SECONDS = 120
"""How long after its record a clean Review 1 may stay without a start before that is an error."""
NOT_STARTED = "light_not_started"
"""The reason of the question `overdue` records."""
_COLUMNS = slice(13, 13 + review_columns.COUNT)
"""The review columns in a row of `facts._FACTS_RECORDED`."""
_STARTED = (
    "SELECT x.at, EXISTS (SELECT 1 FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id"
    " AND r.key = i.key AND r.outcome = 'done' WHERE i.repo_id = x.repo_id AND i.number = x.number"
    " AND i.head_sha = x.head_sha AND i.kind IN ('ci_dispatch', 'ci_recover') AND (i.detail ->> 'records') = 'true'"
    " AND COALESCE(i.detail ->> 'cycle', '0') = %s),"
    " (SELECT (f.facts ->> 'fork')::boolean FROM hub.core_pull_facts f WHERE f.repo_id = x.repo_id"
    " AND f.number = x.number)"
    " FROM hub.pull_record x JOIN hub.core_review v ON v.record_id = x.id"
    " WHERE x.repo_id = %s AND x.number = %s AND x.head_sha = %s AND x.kind = 'review' AND x.run = 1"
    " AND v.result = 'no_defect'"
)
"""The time of the clean Review 1 record of the head, whether the hub carried a start of it out in the open cycle, and
whether the pull request is a fork's: at most one record (`pull_record_review`), each part by its key."""


def _light(row: Any, found: Mapping[str, Any], pull: Pull) -> LightState:
    """The light checks of the head as the start may know them (module docstring); `pending` where nothing is to be
    started: a run was seen, or the facts of exactly the head say that none is missing."""
    if pull.light_seen:
        return "pending"
    if row[1] == row[0]:
        return "missing" if found.get("light_missing") is True else "pending"
    policy = found.get(inputs.KEY)
    config = policy.get("config") if isinstance(policy, Mapping) else None
    lifecycle = config.get("lifecycle") if isinstance(config, Mapping) else None
    required = lifecycle.get("required_workflows") if isinstance(lifecycle, Mapping) else None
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
    held = found.get("draft_hold") == "held" and not review_columns.released(
        found.get(review_columns.HELD_AT), columns
    )
    return Assessment(
        head_sha=str(row[0]),
        review1=facts._review(first),
        review2=facts._review(second),
        light=_light(row, found, pull),
        ready_allowed=False,
        merge_allowed=False,
        holds=("draft_hold:held",) if held else (),
    )


@dataclass(frozen=True)
class StartAssessor:
    """The assessor of the start of the light checks (module docstring), only while the review records decide."""

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        fresh = facts.FactsAssessor(records=True).assess(connection, pull)
        return kept(connection, pull) if fresh is None else fresh


def on_kept(connection: Any, pull: Pull) -> tuple[Pull, Assessment | None]:
    """`kept` with the pull request it is of: an assessment on kept facts exists only for a head of the repository's own,
    so a view that counts as a fork's only because the facts are of an earlier head is corrected."""
    found = kept(connection, pull)
    return (pull if found is None else replace(pull, view=replace(pull.view, fork=False))), found


def overdue(
    connection: Any, pull: Pull, chain: routes.Chain, found: Assessment | None, now: datetime
) -> Intent | None:
    """The question of a head whose clean Review 1 record brought no start in time (module docstring); None where no start
    belongs: a run was seen, the assessment names light checks that are not missing or a hold, a conflict, a fork, no
    ordinary route, or a repository whose light checks the platform runs itself (`light.PLATFORM`)."""
    view = pull.view
    if view.tied or view.state != "open" or view.conflict or pull.light_seen or light.platform_runs(view.repo):
        return None
    if found is not None and (found.review1 != "clean" or found.light != "missing" or found.holds):
        return None
    step = routes.classify(chain, head_ref=view.head_ref, base=view.base, fork=False)
    if step.kind != "ordinary" or chain.is_long_lived(view.head_ref):
        return None
    row = connection.execute(_STARTED, (str(view.cycle), pull.repo_id, view.number, view.head_sha)).fetchone()
    if row is None or row[1] or row[2] is True or now - row[0] < timedelta(seconds=START_SECONDS):
        return None
    key = plan.intent_key(view.repo, view.number, view.head_sha, "ask", f"{NOT_STARTED}{plan.cycle_attempt(view)}")
    return Intent("ask", key, view.head_sha, {"reason": NOT_STARTED, "cycle": str(view.cycle)})
