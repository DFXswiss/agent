# HUB-LEADS – whether the hub leads the pull requests of a workgroup is a setting of the workgroup

Whether the hub leads the pull requests of a workgroup is a setting of that workgroup, off by default, which an admin of the organization switches on and off.
The decision is recorded in [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "Whether the hub leads is a setting of the workgroup", and in the addendum of 2026-12-28 to [KONZEPT E-32](../../docs/platform/KONZEPT.md#e-32).

The contract change is additive (ADR-027 section 3) but for the feature switch `hub_leads_pulls`, which is removed with its last reader.
The setting is behind no feature switch.

## API

- `GET /v1/workgroups/{wg}/hub-leads` (`wg:read`, new, `api/INDEX.json`, owner ADR-1417; `api/workgroup-hub-leads.request.json`, `api/workgroup-hub-leads.response.json`): `{enabled, set_by, set_at}`; without a row `enabled` is false and `set_by` and `set_at` are null.
- `PUT /v1/workgroups/{wg}/hub-leads` (`org:admin`, new; `api/workgroup-hub-leads-put.request.json`, `api/workgroup-hub-leads-put.response.json`): the body `{enabled}` (a boolean, no other field) and the same answer as the `GET`.
- The `PUT` is refused on an archived workgroup (`403 forbidden`) and for an agent that acts as a session (`403 mode_needs_instruction`); the same value again changes nothing and is recorded as an `unchanged` repeat (`agent_hub.audit.recorder.unchanged`).
- `GET /v1/config`: `features.hub_leads_pulls` is removed (`api/config.response.json`); a client of before reads an absent switch as off.

## Audit

- `audit/workgroup.hub_leads.json` (new action, `enums/audit-actions.json`): `{enabled}`, the workgroup as the target; written for each change, never for a repetition of the same value.
- `audit/read.workgroup.hub_leads.json` (new read action): empty, the read audit of the `GET` (read resource `workgroup.hub_leads`).
- `src/agent_hub/audit/detail_schemas.py` follows.

## Hub

- The table `hub.wg_hub_leads` (`wg_id` primary key, `org_id`, `enabled`, `set_by`, `set_at`) keeps one row per workgroup; switching off keeps the row (rule E-66), and its row history keeps every change, as for `hub.auto_merge_release`.
- The table comes with hub migration `20261228084800_wg_hub_leads`; the condition every reader puts into a statement it runs anyway is `agent_hub.coordinator.hubleads.on`.
- Each reader reads the setting of the workgroup of the task or the pull request it decides:
  - the coordinator's step (`agent_hub.coordinator.store.STEP_ROW`, once per decision), in the sweep (`coordinator.sweep`) and in the job `coordinator.step`, which a build of a pull request's facts (`agent_hub.automerge.hubfacts`) and the end of a turn wake;
  - its enrolment (`coordinator.enrol`);
  - the pull request flow (the second start of a light run that only its time limit or a proven failure of a runner or of GitHub ended);
  - auto-fix (`coordinator.store.leading`).
- The pull request flow and auto-fix read the workgroup of the pull request's responsible task; a pull request without a responsible task counts as not led.
  Since 2026-12-31 auto-fix reads the workgroup of the open task in the mode the hub drives the pull request for, which is another one while the responsible task is closed or out of the mode.
- The way `hub` of `common.json#/$defs/mode_way` stays: it names a mode the hub switched on itself, now in a workgroup whose setting is on.
- Since 2026-12-31 the setting switched off ends these modes: the job `coordinator.withdraw` switches each mode of the way `hub` off in the workgroup, and the modes a person chose stay on (ADR-1417, addendum "The way back").
  `audit/task.mode_off.json` gets the reason `hub_leads_off` (additive), and `hub.task_mode.reason` takes it with a hub migration.

## Clients

- The web client shows the setting in a section of the workgroup's settings page next to auto-merge; admins of the organization switch it, every other reader sees the state.
- The agent tool reads and sets it with `agent-platform wg hub-leads --wg <wg_id> [--on|--off]`.
- A client of before knows neither route and goes on reading an absent `hub_leads_pulls` as off.
