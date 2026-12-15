"""The live frame `pulls` (ADR-1137 section 7; 03-api.md section 5).

After every write that changed what a read of the stored pull requests answers, the writer calls `send` with the
organizations whose rows changed, after its transaction committed: each organization's browsers get one content-free
frame `pulls` (`{org_id}`) and read the pull requests again. The pull reader (`agent_hub.pulls.reader`) and the
webhook hand-off of ADR-1137 section 3 share this one function.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from agent_hub.stream.publish import Audience, publish

FRAME = "pulls"


def send(org_ids: Iterable[UUID | str]) -> list[UUID]:
    """One frame `pulls` per organization (each once, in the order of their IDs); the organizations it went to."""
    found = sorted({UUID(str(org)) for org in org_ids}, key=str)
    for org in found:
        publish(Audience("org", org), FRAME, {"org_id": str(org)})
    return found
