"""Background jobs of the consumption (ADR-027 section 4): the kept figures of the tasks
(`agent_hub.consumption.figures`, ADR-477 section 4)."""

from __future__ import annotations

from agent_hub.consumption import figures
from agent_hub.jobs import Job

JOBS = [Job("consumption.task_figures", figures.SECONDS, figures.TaskFigures())]
