"""The job of auto-merge: `automerge.hub_decide` every `hubdecide.SWEEP_SECONDS`, the hub's own decision of finished
links (`agent_hub.automerge.hubdecide`, ADR-695 section 10 point 9). It reads nothing while the hub hands no attempt to
its merge executor."""

from __future__ import annotations

from agent_hub.automerge import hubdecide
from agent_hub.jobs import Job

JOBS = (Job("automerge.hub_decide", hubdecide.SWEEP_SECONDS, hubdecide.sweep),)
