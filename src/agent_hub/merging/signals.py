"""Signal subscribers of the merging area (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

A merge request may wait for the end of a push or of a conflict order on its branch (`basetake.BUSY`, ADR-1660 section
4). `operation.finished` and `pull.fix_ended` come after the commit that ended one, so the executor's next pass begins
now while a request waits (`basewait.moved`): no statement here, and nothing at all while none does.

The check of a merge result (`mergecheck`) goes on when the run of its group ended, its base moved or a list of the base
was stored: `pulls.branches` says so after that commit, and the job looks at once (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.autofix.store import FIX_ENDED_SIGNAL
from agent_hub.jobs import wake
from agent_hub.merging import basewait, mergecheck
from agent_hub.operations.steps import FINISHED_SIGNAL
from agent_hub.pulls.redbranch.told import BRANCHES


def on_ended(_name: str, _ids: Mapping[str, Any]) -> None:
    """Work on a branch may have ended (module docstring)."""
    basewait.moved()


def on_branches(_name: str, _ids: Mapping[str, Any]) -> None:
    """A listed branch or the run of a group changed (module docstring)."""
    wake(mergecheck.CHECK_JOB)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    FINISHED_SIGNAL: [on_ended],
    FIX_ENDED_SIGNAL: [on_ended],
    BRANCHES: [on_branches],
}
