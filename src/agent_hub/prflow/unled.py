"""The pull requests no task leads in the flow (ADR-1921, amendment of 2026-12-27): the hub starts their light checks
without a Review 1.

The hub orders a review only for the pull request of a task, and it starts the light checks on a clean Review 1. So a
pull request a person opened by hand got neither, and it reached `develop` without a check. No merge happens without
green light checks on its head any more, so they start here without a review.

Only the wait for Review 1 falls, and only while the light checks of the head are not green (`waives`): the hub plans
their start, their re-run, its explaining status and the question when no start helped (`measured.kept`), never Ready or
the merge. Once they are green, or a review is recorded, the pull request is planned as every other one.

It is known by the hub's own rows (`IS_ONE`): no open task is linked to it as `coordinator.store` drives one, and
`SETTLE` passed since it was opened, because the link of a task is stored after GitHub told the hub of the pull request.

Where the platform runs the light checks itself (`light.PLATFORM`) the hub's CI controller runs them for such a pull
request by the same `IS_ONE` (`agent_hub.cicontrol.store`), so nothing starts here."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta

from agent_hub.coordinator import light
from agent_hub.coordinator import store as coordinator

from . import measured
from .events import View
from .plan import Assessment, Intent

SETTLE = timedelta(minutes=5)
"""How long after its opening a pull request without a task counts as unled; its entry on GitHub waits as long
(`cistatus`)."""
NO_TASK = (
    "NOT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number"
    f" AND t.state <> 'closed' AND {coordinator._TASK_LINK})"
)
"""Over the rows `p` of `hub.core_pull` and `r` of `hub.core_repo`, by the index `core_pull_task_pull`."""
IS_ONE = f"p.created_at <= now() - interval '{SETTLE.total_seconds():.0f} seconds' AND {NO_TASK}"
"""Over the same rows."""
WAIVED = frozenset({"missing", "invalid"})
"""The states of Review 1 that say nobody reviewed the head; one with defects waits for its fix, which is a new head."""
WANTED = frozenset({"missing", "failed"})
"""The states of the light checks that need the hub: to start them, or to start red ones once more."""


def waives(view: View, found: Assessment) -> bool:
    """Whether the light checks of an unled pull request go on without its Review 1: never for a fork, whose workflow
    files would run with the repository's secrets, never past a hold or a conflict, and not where the platform runs the
    light checks itself (`light.PLATFORM`), whose controller starts them."""
    if view.fork or view.conflict or found.holds or light.platform_runs(view.repo):
        return False
    return found.review1 in WAIVED and found.light in WANTED


def assessed(view: View, found: Assessment) -> Assessment:
    """The assessment as the light checks read it: without the wait for Review 1 while `waives` holds."""
    if not waives(view, found):
        return found
    return replace(found, review1="clean", ready_allowed=False, merge_allowed=False)


def kept(intents: Iterable[Intent]) -> tuple[Intent, ...]:
    return measured.kept(intents)
