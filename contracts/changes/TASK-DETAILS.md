# TASK-DETAILS – the task's tab "Details" in the web client

Additive contract changes (ADR-027 section 3).
The web client's task page has a tab "Details" (06-web.md section
5.2b): the task itself as a ticket, with the state of its agent ("In progress", "Waiting for a question", "No agent").
That state is the task's attention record (KOR-39, the overview of HOME-COUNTS); there is no second state logic.

- `api/task-get.response.json`: `attention` (optional, `attention_row` or null): the task's attention record, null
  while the backfill has not derived one.
  The web client also follows its `attention` frames.
- `enums/ui-views.json`: the view type `task.details` (`/o/:org/t/:task#details`), so the UI health report names the
  tab instead of counting it under the default tab.

Clients of before this change ignore the added field; a web client reading an older hub without it shows the state as
"Not known yet" (or "No agent" for a task never started) until a frame brings the record.
An older hub counts reports
of `task.details` as `other`.
