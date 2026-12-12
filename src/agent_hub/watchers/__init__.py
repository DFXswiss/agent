"""Watchers and mentions of a task and the notifications of its changes (ADR-906 section 9; work package WM-16a).

- `store`: who watches a task (`hub.task_watcher`), by choice or as its creator, an assignee or a mentioned person;
- `changes`: what a change of a task does for its watchers - the automatic watchers and the notification rows;
- `mentions`: whom the client that stored a text named as mentioned in it (`hub.task_mention`);
- `notification_kinds`: the four kinds of this data, registered with the mechanism
  (`agent_hub.notifications.kinds`, `agent_hub.notifications.work`);
- `task_reader`: `watching` of the per-reader object (`agent_hub.tasks.reader`);
- `routes`, `signals`: the routes of the feature `work_management` and the after-commit work.

Everything here belongs to the feature `work_management` (`agent_hub.features`): while it is off no route of the area
exists, no watcher row and no notification row of its kinds is written, and stored rows stay as they are.
"""
