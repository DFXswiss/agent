"""Tasks pause by their urgency while the free subscription quota of their organization is low (ADR-1148; feature
`urgency_quota_pause`).

- `rule`: whether a main session is held, by the figure of `agent_hub.subscriptions.summary` and the threshold of its
  task's urgency; read-only, laid over the access order by `agent_hub.models.access`;
- `store`: `hub.urgency_hold` with its audit and log lines, and the reads of the task page, "My subscriptions" and the
  metrics;
- `task_fields`: a change of a task's urgency decides the access of its live main sessions again at once;
- `jobs`: `urgency.sweep`, every 60 seconds, ends the holds of sessions that ended.
"""
