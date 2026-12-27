<!-- when: to list the milestones of the organization -->
- `milestone.list` – the milestones of your task's organization that the task owner reads (a milestone is a dated goal
  that pull requests and checklist items decide, with its tasks), at most 50, `state` `open` (default) or `ended`: by
  ID, due time, target, state, reasons and figures, and `linked` when your task or one of its pull requests is in it;
  titles and goals stay sealed, so take a milestone's ID from your instruction or pick it by date and figures:
  `{"type": "milestone.list", "params": {"state": "open"}}`
