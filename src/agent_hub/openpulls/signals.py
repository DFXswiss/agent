"""The guard's step after a turn or an operation (ADR-027 section 4, ADR-1517 section 12).

While a session of a task works or an operation of it runs, the guard leaves its pull requests alone
(`agent_hub.openpulls.store`, rule 3). `session.rested` and `operation.finished` say after their commit that one of them
ended, so the task is noted for the job `openpulls.step` (`noted`): one entry in memory, on the emitter's thread."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.openpulls import noted
from agent_hub.operations.steps import FINISHED_SIGNAL
from agent_hub.sessions.transitions import RESTED_SIGNAL


def on_ended(_name: str, ids: Mapping[str, Any]) -> None:
    """Work of the task ended (module docstring)."""
    noted.note_task(UUID(str(ids["task_id"])))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {RESTED_SIGNAL: [on_ended], FINISHED_SIGNAL: [on_ended]}
