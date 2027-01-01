"""The live frame `pulls` (ADR-1137 section 7; 03-api.md section 5).

After every write that changed what a read of the stored pull requests answers, the writer calls `send` with the
organizations whose rows changed, after its transaction committed: each organization's browsers get one content-free
frame `pulls` (`{org_id}`) and read the pull requests again. The pull reader (`agent_hub.pulls.reader`) and the
webhook hand-off of ADR-1137 section 3 share this one function.

A writer of what the page "Pull Requests" counts calls `counted` instead: it also wakes the job `pulls.course`, whose
chart over time then follows by the event (KONZEPT E-105, ADR-1516 section 17).
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from agent_hub.jobs import wake
from agent_hub.stream.publish import Audience, publish

FRAME = "pulls"
COURSE = "pulls.course"
"""The job of the chart over time (`agent_hub.pulls.course`)."""
COUNTS = "pulls.counts"
"""The job of the counts of the core repositories (`agent_hub.pulls.counts`), wakeable; its name stands here because
modules that job imports wake it."""


def send(org_ids: Iterable[UUID | str]) -> list[UUID]:
    """One frame `pulls` per organization (each once, in the order of their IDs); the organizations it went to."""
    found = sorted({UUID(str(org)) for org in org_ids}, key=str)
    for org in found:
        publish(Audience("org", org), FRAME, {"org_id": str(org)})
    return found


def counted(org_ids: Iterable[UUID | str]) -> None:
    """`send` after what the page counts of these organizations changed, and the next pass of the course now."""
    orgs = list(org_ids)
    send(orgs)
    if orgs:
        wake(COURSE)
