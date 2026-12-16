"""Sprints, the backlog and story points (ADR-906 section 4; work package WM-07).

- `store`: the sprints of a board (`hub.sprint`) - created, started, completed, archived, never deleted -, the moves of
  the tasks an act on a sprint or a board makes under the container rule, and the bounds;
- `locks`: the organization's lock of its sprints, place 2c of `agent_hub.workitems.store.LOCK_ORDER`;
- `task_fields`: `sprint_id` and `points` of `PUT /v1/tasks/{task}/fields`, with the unit of a parent and its
  sub-tasks;
- `task_reader`: `points_children` and `points_total` of the per-reader object;
- `query_fields`: the query fields `sprint` and `points` and the functions `openSprints()`, `futureSprints()` and
  `closedSprints()`;
- `transition_conditions`: the condition `points_required`;
- `notification_kinds`: the kind `sprint.state` of a sprint's start and end;
- `health`, `view`: sprint health and the backlog the hub computes;
- `routes`: the routes of sprints and the backlog.

Everything here belongs to the feature `work_management` (`agent_hub.features`): while it is off no route of the area
exists, the fields and query fields are refused, the task row carries neither field, no `sprint.state` is written, and
stored rows stay as they are - the trigger `task_tree_sprint` keeps them valid whatever the switch says (invariant 10).
"""
