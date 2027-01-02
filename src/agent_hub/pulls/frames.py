"""The live frame `pulls` (ADR-1137 section 7; 03-api.md section 5).

After every write that changed what a read of the stored pull requests answers, the writer calls `send` with the
organizations whose rows changed, after its transaction committed: each organization's browsers get one content-free
frame `pulls` (`{org_id}`) and read the pull requests again. The pull reader (`agent_hub.pulls.reader`) and the
webhook hand-off of ADR-1137 section 3 share this one function. A rare change that no later write shows again sends the
frame with its own commit instead (`tell_org`). `tell_persons` sends it to persons instead, with the
count of what they read over all their organizations (`agent_hub.release.totals`).

A writer of what the page "Pull Requests" counts calls `counted` instead: it also wakes the job `pulls.course`, whose
chart over time then follows by the event (KONZEPT E-105, ADR-1516 section 17). `tell` notes of which organizations an
event came, from which source and when (`take`), so that job can say of a change it finds by itself that the event of
its source was lost.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.jobs import wake
from agent_hub.stream.bus import tell as tell_committed
from agent_hub.stream.publish import Audience, Published, publish

FRAME = "pulls"
COURSE = "pulls.course"
"""The job of the chart over time (`agent_hub.pulls.course`)."""
PAGE, READ = "page", "read"
"""The sources of an event `tell` names: what the page counts or who reads what (`counted`), and a finished read of a
repository's past (`agent_hub.pulls.lives`)."""
_LOCK = threading.Lock()
_TOLD: dict[tuple[UUID, str], float] = {}
"""The organizations `tell` named since the last `take` with the source, each with the first time (`time.monotonic`)."""


def send(org_ids: Iterable[UUID | str]) -> list[UUID]:
    """One frame `pulls` per organization (each once, in the order of their IDs); the organizations it went to."""
    found = sorted({UUID(str(org)) for org in org_ids}, key=str)
    for org in found:
        publish(Audience("org", org), FRAME, {"org_id": str(org)})
    return found


def tell_org(connection: psycopg.Connection[Any], org: UUID) -> None:
    """The frame of `send` for one organization, sent by the running transaction with its commit, as `tell_persons`
    does, so a process that stops right after it leaves no page untold; for rare changes alone."""
    tell_committed(connection, Published(Audience("org", org), FRAME, {"org_id": str(org)}))


def tell_persons(connection: psycopg.Connection[Any], persons: Mapping[UUID, UUID]) -> None:
    """One frame `pulls` to each person, naming one of the person's organizations (`{person: organization}`): for what a
    page reads over every organization of the person, since an open page hears the frames of one organization alone.
    The running transaction sends them with its commit (`agent_hub.stream.bus.tell`), so a process that stops right
    after it leaves no page untold; for rare changes alone."""
    for person, org in sorted(persons.items()):
        tell_committed(connection, Published(Audience("user", person), FRAME, {"org_id": str(org)}))


def counted(org_ids: Iterable[UUID | str]) -> None:
    """`send` after what the page counts of these organizations changed, and the next pass of the course now."""
    orgs = list(org_ids)
    send(orgs)
    tell(UUID(str(org)) for org in orgs)


def tell(org_ids: Iterable[UUID], source: str = PAGE) -> None:
    """Something the course of these organizations is counted from changed (`source`): its next pass now. On any thread,
    after the commit of the change."""
    orgs = list(org_ids)
    if not orgs:
        return
    with _LOCK:
        for org in orgs:
            _TOLD.setdefault((org, source), time.monotonic())
    wake(COURSE)


def take() -> dict[tuple[UUID, str], float]:
    """The organizations told since the last call with the source, each with the first time."""
    with _LOCK:
        found = dict(_TOLD)
        _TOLD.clear()
    return found
