# PR-AUTO-FIX – the hub orders the fix of a merge conflict as priority 1

[ADR-1088](../../docs/platform/adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), feature switch `auto_fix_conflicts` (where it is on: `src/agent_hub/features.json`).
While the switch is off, nothing below exists: no route, no field, no hint, no notification kind and no event kind.
The hub decides on its central pull request state (ADR-1088, interface I-1 to I-7); no device reads GitHub for it and no device sends facts.

## Configuration
- `GET /v1/config` publishes `features.auto_fix_conflicts`; a hub older than the feature lacks it, which a client reads as off.

## Device: `GET /v1/device/fix-orders`
- `device:wg`; answers `{orders}` (`device-fix-orders.response.json`), the open orders (`ordered`, `handed`) of the tasks whose newest main session runs on the calling device.
- An order is `{id, task_id, session_id, priority, prompt_id, text, chat, rehand_after_s, hold_s}` (`objects.json#/$defs/fix_order`).
- `priority` is 1, `text` is the hub's instruction v3 with its last line.
- `prompt_id` is a UUIDv7 derived from the order and the session (the order's time, and bits of SHA-256 over `id` and `session_id`): the same for every hand-over to that session, another one for a session the hub woke for the same order.
- `chat` `{repo, number, head_sha, base_ref, base_sha}` holds the facts of the sealed chat event the device writes with the hand-over.
- `rehand_after_s` (300) is the time after which the device hands a handed order again whose prompt was not taken.
- `hold_s` (900) is the longest the device holds a person's prompt back behind a handed priority-1 prompt that was not taken.

## Device: `POST /v1/device/fix-orders/{id}`
- `device:wg`; takes `{outcome, session_id, code}` with `outcome` `handed`, `taken`, `lost` or `refused` and answers `{state}`.
- `session_id` is the order's session with every outcome; `code` is the guest's refusal code (e.g. `guest_unsupported`) with `refused` and null with every other outcome; another body is `400`.
- `taken` makes the order's link told for ADR-608 through the device's own report (`told_session_id`, see below); `lost` orders it again for the next session, or ends it `outdated` once the setting is `off`; `refused` ends the order `lost` with reason `undelivered`.
- An order of another device's session is `404 not_found`; an outcome of an order that is not open changes nothing and answers its state.
- While another request holds the order's pull request longer than 50 ms the hub answers `503 unavailable` with `Retry-After: 1` and takes nothing; the device reports the outcome again with its next fetch.

## Device: `GET /v1/device/pr-watch`
- An item carries `auto_fix {open, fixing}` (`objects.json#/$defs/auto_fix_open`): `open` is true while `fixing` is not empty; `fixing` lists (possibly empty) the pull requests, as `<owner>/<name>#<number>` in lower case, of the watching task's orders that are open, or taken while their turn runs (a taken order the hub settled once its turn ended is not read again).
- The hub cannot read which pull request a link names; the device opens the link's body and hands no conflict notice of its own only for a link whose pull request an open order's `chat {repo, number}` names (the same as in `fixing`), and reports that link told (`told_session_id`) by the session that took the order.
- `POST /v1/device/pr-watch` carries nothing new of auto-fix.

## Device hint
- `fix_order_now` `{type}`: fetch the fix orders now; sent when the hub makes or re-opens an order of a task whose newest main session runs on the device.

## Browser routes (03-api.md section 4.6)
- `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<number>` (`org:member`; `pull` 1 to 50 times, `#` sent as `%23`) answers `{items: [{pull, auto_fix}]}` (`org-pulls-auto-fix.response.json`) in the order asked: `pull` in lower case, `auto_fix` null for a pull request the hub's central state does not hold in the organization.
- A missing, malformed or over-long `pull` list is `400 request_invalid` at `/pull`; audit `read.org.pulls_auto_fix`.
- `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` `{setting: on|off}` (`wg:write` on the workgroup of the pull request's newest task link, since 2026-12-29 also `org:admin` while that workgroup is not archived, persons only) answers the pull request's `auto_fix`.
- A pull request the central state holds and no task is linked to yet is set by an admin of the organization (`org:admin`), so the opt-out is stored before the first order exists.
- A session's request and a member without the right are `403 forbidden`; a pull request the central state does not hold in the organization is `404 not_found`, and so is every request of a person who is no active member of it and every request while the switch is off.
- While another request holds the pull request longer than 50 ms the hub answers `503 unavailable` with `Retry-After: 1` and changes nothing; the client sends the setting again.
- `off` outdates an order not handed yet (never sent, it uses up nothing); a handed one runs to its end.
- `on` again: the hub's next decision orders a conflict that is still open, also on the same head, unless an order of that head was handed before or its session was told of it otherwise (ADR-1088 section 4, as amended on 2027-01-02).
- Audit `pr.auto_fix_setting {pull_id, setting}`.

## Link reads and the stream
- The link rows (`GET /v1/workgroups/{wg}/pr-links`, one link, the `link` of the involvement reads) and the stream frame `pr_watch` carry nothing of auto-fix: a client names each link's pull request by repository and number from the link's opened body and uses the two browser routes.
- `auto_fix` (`objects.json#/$defs/pr_link_auto_fix`) is `{setting, effective, state, reason, last_ordered_at, order, step}`.
- `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`; `order` is `{id, state, at}` or null.
- `step` `{reason, url}` is the step that unblocks a blocked state, else null; `url` is the install link of the platform's App on the fork's owner for `fork_unwritable`, else null.

## Notification
- Kind `pr.conflict_unfixable` (preference key `conflict_fixes`): `ref` `<reason>:<order id>:<pull id>`, `detail {order_id, pull_id, reason}`.
- To the responsible task's assignee, else its owner, once per pull request, head and reason.
- `no_task` (no open responsible task) goes to the assignee, else the owner, of the task of the pull request's newest `created` link (its owner), also when that task is closed; without a `created` link to that of the task of its newest `pushed`, `rebased` or `resolved_conflicts` link; with neither, nobody is notified and the hub audits `no_task` once per pull request and head.

## Audit
- `pr.auto_fix {pull_id, event, order_id, reason, code}` with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified`.
- `pr.auto_fix_setting {pull_id, setting}`.
- `read.device.fix_orders`: the device's read of its fix orders; `read.org.pulls_auto_fix`: a person's read of auto-fix by repository and number.

## Event kind
- `pr.fix_instruction` (scope `wg`, author the device of the session, `device_assigned_wg_session`): `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2 or 3 (a hub before version 3 sends 2), priority: 1, session_id}` with the full commits of the order, sealed like the session's other events.

## Enums
- `enums/auto-fix-states.json` (order states) and `enums/auto-fix-reasons.json`.
