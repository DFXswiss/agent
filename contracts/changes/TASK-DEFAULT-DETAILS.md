# TASK-DEFAULT-DETAILS – the plain link of a task opens the task

Ordering change, no new or removed field or type (ADR-027 section 3).
The owner decided on 2026-12-02: "wenn ich sage
gib mir den link zum task dann will ich den task, nicht claude code" and "nein, ich will dass es der default der
plattform so macht" ([ADR-105](../../docs/platform/adr/105-claude-code-view-as-task-default.md), addendum of
2026-12-02).
The tab "Details" (06-web.md section 5.2b, "the task itself as a ticket") is the first tab of the task page
and opens for `/o/:org/t/:task` without `tab`; "Claude Code" (`?tab=terminal`) is a tab a person chooses.

- `enums/ui-views.json`: in `patterns` and in the list `views`, `task.details` comes first of the task page's types, so
  a report names a task page without `tab` (or with an unknown one) `task.details` instead of `task.terminal`.
  No type
  and no pattern is added or removed; the hub's copy (`agent_hub.telemetry.views`) follows the order and uses the list
  as a set, so an older hub or client counts every report as before.

Every link that names a tab (`?tab=terminal`, `?tab=details`, …) opens that tab as before.
