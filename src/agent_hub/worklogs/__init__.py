"""Time logging and estimates of a task (ADR-906 section 9; work package WM-16b).

- `store`: the work logs of a task (`hub.work_log`) - logged, voided and replaced, never changed or deleted -, the
  remaining estimate a log or a void changes, and the time sums of a task and of its children;
- `task_fields`: the two estimates `estimate_seconds` and `remaining_seconds` of `PUT /v1/tasks/{task}/fields`;
- `task_reader`: `time_children` and `time_total` of the per-reader object (`agent_hub.tasks.reader`);
- `query_fields`: the query fields `original_estimate`, `remaining_estimate` and `time_spent`;
- `routes`: the three routes of the work logs.

Everything here belongs to the feature `work_management` (`agent_hub.features`): while it is off no route of the area
exists, the fields and query fields are refused, the task row carries no `time`, and stored rows stay as they are.
"""
