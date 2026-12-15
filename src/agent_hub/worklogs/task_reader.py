"""The per-reader part of the time area (ADR-906 sections 9 and 11; work package WM-16b): `time_children` and
`time_total` of the `task_reader` object (`agent_hub.tasks.reader`).

- `time_children {original, remaining, spent}`: the sums over a task's children - the original and the remaining
  estimates of the children that hold one (null when none does) and the time spent on them (the sum of their live
  logs, 0 without any). Over the direct children, as the progress `children` of WM-03 counts them.
- `time_total {original, remaining, spent}`: the task's own figures (`time` of its row) plus those of its children,
  so no client adds them up (invariant 7).

A tree lives in one workgroup (invariant 3), so whoever reads a task reads all its children and the figures are the
same for every such reader; the sums still join only children of the parent's own workgroup. They stand in the
per-reader object because they are counted at read time over other rows (ADR-906 section 13): a log on a child would
otherwise have to send its parent's frame. Every task of an answer has both, also one without children; two
statements count the whole page.
"""

from __future__ import annotations

from agent_hub.worklogs.store import children_sums, total_sums

FIELDS = {"time_children": children_sums, "time_total": total_sums}
