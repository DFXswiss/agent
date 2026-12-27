"""Background job of the process analysis (ADR-027 section 4): the fold of the sessions' figures every 10 s
(`agent_hub.analysis.figures.run_fold`, V54)."""

from __future__ import annotations

from agent_hub.analysis.figures import FOLD_SECONDS, run_fold
from agent_hub.jobs import Job

JOBS = [Job("analysis.session_figures", FOLD_SECONDS, run_fold)]
