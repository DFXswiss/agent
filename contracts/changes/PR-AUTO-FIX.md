# PR-AUTO-FIX – the hub orders the fix of a merge conflict as priority 1

[ADR-1088](../../docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), feature switch `auto_fix_conflicts` (on in `dev` and `local`, off in `stg` and `prd`).
While the switch is off, nothing below exists: no route, no field, no hint, no notification kind and no event kind.

## Configuration
- `GET /v1/config` publishes `features.auto_fix_conflicts`; a hub older than the feature lacks it, which a client reads as off.

## Device: `GET /v1/device/pr-watch`
- An item carries `auto_fix {in_effect, read_only, responsible, order}` (`objects.json#/$defs/auto_fix_assignment`) for a link with auto-fix in effect and for a link assigned for reading only.
- `responsible` is `link_task` (the link's own task is open), `last_pusher` (the task of the newest `pushed` or `rebased` involvement row is open) or `none`.
- `read_only` true: a closed task's link without an open responsible task, assigned to the device of the closed task's newest main session; the device reads and reports it, tells nothing, hands nothing and starts nothing.
- `order` `{id, conflict_key, head_key, priority, state}` is the open order the device has not reported an outcome of (`state` `ordered` or `handed`), else null.

## Device: `POST /v1/device/pr-watch`
- An item whose assignment carried `auto_fix` may carry `auto_fix {facts, outcome}` (`auto_fix_report`).
- `facts` `{head_key, writable, unwritable, sealed_step}` with a `conflict`: the head key (04-crypto.md section 4.11b, label `pr-fix-head`), whether the task's identity can write the head branch, why not (`fork_unwritable`, `branch_protected`, `repo_not_allowed`, `identity`, `not_connected`) and the unblocking step sealed under the workgroup key (label `pr-fix-step`).
- `outcome` `{id, outcome, session_id, code}` with `outcome` `handed`, `taken`, `outdated`, `lost` or `refused`.
- The answer item carries `auto_fix {state, reason, order, again_s}` (`auto_fix_answer`): the link's state, the reason of a blocked state, the order to carry out right after the report, and `again_s` (15, 30, 60 for the first three reports in a row of `checking` with reason `pending`; null otherwise).

## Device hint
- `pr_watch_now` `{type}`: run the watch round now; sent after a stored `push` webhook delivery (at most once per device every 30 seconds) and after a client's recheck.

## Browser routes (03-api.md section 4.6)
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` `{setting: on|off}` (`wg:write`) answers the link's `auto_fix`; a session's request is `403 forbidden`; audit `pr.auto_fix_setting {epoch, setting}`.
- `POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck` `{}` (`wg:write`) answers `{recheck_at}`: the link goes first in the next assignment and its watching device is hinted; the hub decides nothing on the client's read.
- Both answer `404 not_found` for an unknown link, and for every request while the switch is off.

## Link reads and the stream
- `GET /v1/workgroups/{wg}/pr-links`, `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`, the `link` of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` and the stream frame `pr_watch` carry `auto_fix {setting, effective, state, reason, last_ordered_at, order, step}` (`pr_link_auto_fix`).
- `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`; `step` `{task_id, sealed}` is the sealed step of a blocked state, else null.

## Notification
- Kind `pr.conflict_unfixable` (preference key `conflict_fixes`): `ref` `<reason>:<order id>:`, `detail {order_id, reason}`; to the responsible task's assignee, else its owner, once per link, head and reason.

## Audit
- `pr.auto_fix {epoch, event, order_id, reason, code}` with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified`.
- `pr.auto_fix_setting {epoch, setting}`.
- `pr.recheck {epoch}`: a client asked the hub to read a link again.

## Event kind
- `pr.fix_instruction` (scope `wg`, author the device of the session, `device_assigned_wg_session`): `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2, priority: 1, session_id}`, sealed like the session's other events.

## Enums
- `enums/auto-fix-states.json` (order states and link states) and `enums/auto-fix-reasons.json`.
