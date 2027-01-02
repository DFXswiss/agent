"""The responsible task of a core pull request as a decision reads it (ADR-3826, fifth amendment).

`hub.core_pull.responsible_task` may lag for a moment: a route whose change moves it does not wait for a row a push or a
read holds, it leaves a mark and the job `pulls.claims` stores the value (`agent_hub.pulls.claims`). Lists, filters,
notices and sweeps read the column and follow with the job. The decisions about a session's work (its operations, the
reviews, the notes, the open work, the repairs, the ignores) read `NOW` instead, which applies the rule itself while a
mark stands. A module without imports, so every area can read it."""

from __future__ import annotations

from typing import LiteralString

NOW: LiteralString = "hub.core_pull_task_now(p.repo_id, p.number, p.org_id, p.title, p.responsible_task)"
"""The responsible task of the row `p` of `hub.core_pull`: one probe of an index more than the column."""
