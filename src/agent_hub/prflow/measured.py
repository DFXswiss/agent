"""The pull requests with the results of a measuring run in the flow (ADR-2852): the hub starts their light checks, and
nothing else of the flow is theirs.

Such a pull request holds only values the repository's own scripts wrote, and a person merges it. A review or a fix
needs a model, and the run has to end while every model provider is down: so the hub orders none, and neither takes the
pull request out of draft nor asks for its merge.

It is known by the hub's own row alone (`IS_ONE`): a finished measuring run names exactly this repository, number and
head. Only the job `measuring.publish` writes that row, so no title, label, branch or author makes a pull request one,
and a commit somebody adds to it ends the exemption.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from .plan import Assessment, Intent, IntentKind

IS_ONE = (
    "EXISTS (SELECT 1 FROM hub.measuring_run m WHERE m.repo_id = p.repo_id AND m.number = p.number"
    " AND m.commit_sha = p.head_sha)"
)
"""Over the row `p` of `hub.core_pull`, by the index `measuring_run_pull`."""
KINDS: frozenset[IntentKind] = frozenset({"status", "ci_dispatch", "ci_recover", "ci_rerun", "ci_cancel"})
"""What the flow still does: the light checks and the hub's explaining status, all without a model; and it records that
no start of the light checks helped or came in time (`kept`)."""
ASKS = frozenset({"ci_lost", "light_not_started"})
"""The reasons of the questions it records (`kept`): every start was lost, or none came in time (`start.overdue`)."""


def assessed(found: Assessment) -> Assessment:
    """The assessment without the reviews: they hold back neither the light checks nor anything else, and the hub's
    Ready and merge are never allowed."""
    return replace(found, review1="clean", review2="clean", ready_allowed=False, merge_allowed=False)


def kept(intents: Iterable[Intent]) -> tuple[Intent, ...]:
    """The intents of `KINDS`, and the questions `ASKS` of the light checks: records alone, without which a head whose
    starts were all lost or never came would end in silence."""
    return tuple(
        intent
        for intent in intents
        if intent.kind in KINDS or (intent.kind == "ask" and intent.detail.get("reason") in ASKS)
    )
