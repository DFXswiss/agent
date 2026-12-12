# MONITORING-UNASSIGNED – the unassigned monitoring entries on a subpage

Additive contract change (ADR-027 section 3).
The web client's monitoring page (`/o/:org/monitoring`, 06-web.md section
9.1) no longer lists the entries not assigned to a listed device or VM (VMs of an unlisted device, sessions without a
known VM – mostly paused sessions and sessions being continued).
They have a subpage of their own,
`/o/:org/monitoring/unassigned`, reached through one quiet link with their number on the monitoring page.

- `enums/ui-views.json`: the view type `monitoring.unassigned` (`/o/:org/monitoring/unassigned`), listed after
  `monitoring`, so the UI health report names the subpage instead of counting it as `other`.
  The hub's copy
  (`agent_hub.telemetry.views`) carries it.

A hub that does not know the type yet counts reports of `monitoring.unassigned` as `other`, as the file says.
No
endpoint, field or event changes: both pages read the same `GET /v1/monitoring/overview` and the same live frames.
