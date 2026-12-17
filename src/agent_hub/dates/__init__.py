"""Start and due dates, the overdue state, the timeline and the due-day job (ADR-906 section 5 and section 9; work
package WM-09). Everything belongs to the feature `work_management` (ADR-906 section 11).

- `task_fields`: `start_date` and `due_date` of `PUT /v1/tasks/{task}/fields` (`agent_hub.tasks.fields`);
- `task_reader`: `overdue` of the per-reader object (`agent_hub.tasks.reader`), for the reader's day;
- `query_fields`: the query fields `start` and `due` (`agent_hub.tasks.query`, kind `day`);
- `transition_conditions`: `due_date_required` (`agent_hub.workflows.conditions`);
- `notification_kinds`: `task.due` (`agent_hub.notifications.kinds`);
- `timeline` and `routes`: `GET /v1/orgs/{org}/topics/{topic}/timeline`;
- `due` and `jobs`: the job `dates.due`, which finds the tasks whose due day is reached.
"""
