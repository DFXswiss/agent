"""Tasks pause by their urgency while the free subscription quota of their organization is low (ADR-1148; feature
`urgency_quota_pause`).

- `rule`: whether a main session is held, by the kept figure of its organization and the threshold of its task's
  urgency; read-only, laid over the access order by `agent_hub.models.access`;
- `store`: `hub.urgency_hold` with its audit and log lines, the kept figure `hub.urgency_figure`, and the reads of the
  task page, "My subscriptions" and the metrics;
- `task_fields`: a change of a task's urgency records a signal on the request's effects;
- `signals`: after the answer, that signal decides the access of the task's live main sessions again on the
  notification worker;
- `jobs`: `urgency.sweep`, every 60 seconds, ends the holds of sessions that ended and, while the switch is off, those
  of live sessions, one task per short transaction, and while the switch is on keeps the figure of every organization
  with a live session on its subscriptions (computed with `agent_hub.subscriptions.summary`).
"""
