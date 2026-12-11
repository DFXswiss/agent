"""The decision of the model access (`agent_hub.models.access`, ADR-818) imports the session area, the credentials
and the notifications - and the presence of a device (`agent_hub.stream.presence`), which the session area imports,
calls the decision when a runner announces that it obeys the orders. Each module of that ring must import on its own,
whichever of them a process imports first: the runner's request tests start at `agent_hub.credentials.records`, which
failed while `stream.presence` imported the decision at its top (a partially initialized module)."""

from __future__ import annotations

import subprocess
import sys

import pytest

FIRST = (
    "agent_hub.credentials.records",
    "agent_hub.credentials.eligibility",
    "agent_hub.platformkey.store",
    "agent_hub.notifications.rules",
    "agent_hub.sessions.rows",
    "agent_hub.sessions.controls",
    "agent_hub.stream.presence",
    "agent_hub.models.access",
    # the explanation of a decision orders its candidates with the choice's own function (`access.order_key`), and
    # the read of a session imports the explanation
    "agent_hub.models.explain",
    "agent_hub.tasks.read",
)
"""The modules of the ring, each imported first by a process of its own."""


@pytest.mark.parametrize("module", FIRST)
def test_each_module_of_the_ring_imports_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}, agent_hub.models.access, agent_hub.stream.presence"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
