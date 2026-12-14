# PR-AUTO-FIX – the hub orders the fix of a merge conflict as priority 1

[ADR-1088](../../docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), feature switch `auto_fix_conflicts` (where it is on: `src/agent_hub/features.json`).
While the switch is off, nothing below exists: no route, no field, no hint, no notification kind and no event kind.
The hub decides on its central pull request state (ADR-1088, interface I-1 to I-7); no device reads GitHub for it and no device sends facts.

## Configuration
- `GET /v1/config` publishes `features.auto_fix_conflicts`; a hub older than the feature lacks it, which a client reads as off.

## Device: `GET /v1/device/fix-orders`
- `device:wg`; answers `{orders}` (`device-fix-orders.response.json`), the open orders (`ordered`, `handed`) of the tasks whose newest main session runs on the calling device.
- An order is `{id, task_id, session_id, priority, prompt_id, text, chat, rehand_after_s, hold_s}` (`objects.json#/$defs/fix_order`).
- `priority` is 1, `text` is the hub's instruction v2 with its last line.
- `prompt_id` is a UUIDv7 derived from the order and the session (the order's time, and bits of SHA-256 over `id` and `session_id`): the same for every hand-over to that session, another one for a session the hub woke for the same order.
- `chat` `{repo, number, head_sha, base_ref, base_sha}` holds the facts of the sealed chat event the device writes with the hand-over.
- `rehand_after_s` (300) is the time after which the device hands a handed order again whose prompt was not taken.
- `hold_s` (900) is the longest the device holds a person's prompt back behind a handed priority-1 prompt that was not taken.

## Device: `POST /v1/device/fix-orders/{id}`
- `device:wg`; takes `{outcome, session_id, code}` with `outcome` `handed`, `taken`, `lost` or `refused` and answers `{state}`.
- `session_id` is the order's session with every outcome; `code` is the guest's refusal code (e.g. `guest_unsupported`) with `refused` and null with every other outcome; another body is `400`.
- `taken` counts as told for ADR-608; `lost` orders it again for the next session; `refused` ends the order `lost` with reason `undelivered`.
- An order of another device's session is `404 not_found`; an outcome of an order that is not open changes nothing and answers its state.

## Device: `GET /v1/device/pr-watch`
- An item carries `auto_fix {open}` (`objects.json#/$defs/auto_fix_open`): an order of the link's pull request is open, or taken and its turn has not ended; the device then hands no conflict notice of its own.
- `POST /v1/device/pr-watch` carries nothing of auto-fix.

## Device hint
- `fix_order_now` `{type}`: fetch the fix orders now; sent when the hub makes or re-opens an order of a task whose newest main session runs on the device.

## Browser route (03-api.md section 4.6)
- `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` `{setting: on|off}` (`wg:write` on the pull request's workgroup) answers the pull request's `auto_fix`.
- A session's request is `403 forbidden`; a pull request the central state does not know in the organization is `404 not_found`, and every request while the switch is off.
- `off` outdates an order not handed yet; a handed one runs to its end.
- Audit `pr.auto_fix_setting {pull_id, setting}`.

## Link reads and the stream
- `GET /v1/workgroups/{wg}/pr-links`, `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`, the `link` of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` and of `GET /v1/me/pr-involvement`, and the stream frame `pr_watch` carry `auto_fix` (`pr_link_auto_fix`) of the pull request the link maps to.
- Each such link row also carries `pull_id`: the UUIDv7 of the pull request of the hub's central state the link maps to, null while it maps to none or no central state is bound; `auto_fix` is null then too.
- A client offers the auto-fix switch only for a link with a `pull_id`, and puts the answer of the `PUT` on every link of that `pull_id`.
- `auto_fix` is `{setting, effective, state, reason, last_ordered_at, order, step}`.
- `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`; `order` is `{id, state, at}` or null.
- `step` `{reason, url}` is the step that unblocks a blocked state, else null; `url` is the install link of the platform's App on the fork's owner for `fork_unwritable`, else null.

## Notification
- Kind `pr.conflict_unfixable` (preference key `conflict_fixes`): `ref` `<reason>:<order id>:<pull id>`, `detail {order_id, pull_id, reason}`.
- To the responsible task's assignee, else its owner, once per pull request, head and reason.

## Audit
- `pr.auto_fix {pull_id, event, order_id, reason, code}` with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified`.
- `pr.auto_fix_setting {pull_id, setting}`.
- `read.device.fix_orders`: the device's read of its fix orders.

## Event kind
- `pr.fix_instruction` (scope `wg`, author the device of the session, `device_assigned_wg_session`): `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2, priority: 1, session_id}`, sealed like the session's other events.

## Enums
- `enums/auto-fix-states.json` (order states) and `enums/auto-fix-reasons.json`.

## Removed from the first version
- The assignment's `auto_fix {in_effect, read_only, responsible, order}`, the report's `auto_fix {facts, outcome}` and its answer.
- The hint `pr_watch_now`, the routes `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` and `POST .../recheck`, and the audit action `pr.recheck`.
