"""`watching` of the per-reader object (`agent_hub.tasks.reader`, `<area>/task_reader.py:FIELDS`; ADR-906 section 9):
whether the caller watches the task - a boolean for every task of the answer. It differs per caller, so it stands in
`task_reader` beside the row and never in the row or a frame.
"""

from __future__ import annotations

from agent_hub.watchers.store import watched

FIELDS = {"watching": watched}
