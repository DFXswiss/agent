# ADR-1088: The hub orders the fix of a merge conflict as priority 1

Status: Proposed (2026-12-14); amends [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (with both amendments), [ADR-084](084-fix-conflicts-by-merge-commit.md) section 3 (the instruction text v2) and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) (the responsible task).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: Behind the feature switch `auto_fix_conflicts`, the hub turns the conflict watch of ADR-608 from a notice into an order.
  When the device that watches a linked pull request reports a confirmed conflict, the hub picks the responsible task and orders the platform instruction "fix merge conflicts" (v2) for that task's newest main session, once per pull request, head and base.
  The device builds the text where the link can be opened and hands it as priority 1: ahead of every waiting prompt, after the step the session is in.
  A task that is not running is woken like a person's prompt would wake it; a branch the task cannot write and a pull request without an open responsible task are reported once per head to a person, with the step that unblocks it.
  A person switches it off and on per pull request; the task's chat, `pr show` and the web's pull request view show it.

The owner's order of 2026-12-14 is the task "Hub: resolve merge conflicts of task pull requests automatically, as priority 1", in eight points that sections 2 to 10 take in their order.
In short: the hub notices that a linked pull request turned conflicting and sends the existing instruction "fix merge conflicts" to the responsible task as priority 1, never twice for the same pull request, head and base.
It wakes a task that is not running, reports what cannot be done, and a person can switch it off per pull request; the owner excluded DFXswiss/agent#842 and DFXswiss/agent#947.
(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-608 made every session on a conflicting pull request learn of its conflict.
It tells, it does not order.
Its notice says "if this task still works on the pull request, fix them now, as part of your work" (`agent_runner.github.keeper.TEXTS`, `CONFLICT`).
A person's prompt that waits comes first (`agent_runner.github.watch._waits`), and a working session takes the notice after its turn.
So a conflict waits behind the work the session is doing, and the head of the pull request stays unmergeable for that time.

What exists and what this decision builds on:

- The hub assigns every linked pull request to the device of the watching task's newest main session (`GET /v1/device/pr-watch`, `agent_hub.contexts.watch.assigned`).
- That device reads it every keeper tick (120 s), confirms a conflict by its own merge of the current base tip (c92f3ca0), never reports GitHub's unknown `mergeable` as a conflict or as clean (`checking` with reason `pending`), and reports the state with an opaque conflict key (`POST /v1/device/pr-watch`, `agent_hub.contexts.watch.report`).
- The conflict key is an HMAC over base tip, head and tag under a key of the workgroup used for nothing else (04-crypto.md section 4.11b), so one key is exactly one pull request, head and base.
- The hub already orders the telling (`tell`, ADR-608 amendment "the bound") and starts a session of a task whose session ended (`contexts.watch._wake`, `_start`).
- The hub already decides per link for auto-merge and lets the device carry it out (ADR-695 section 10): this decision follows that pattern.
- The platform instruction "fix merge conflicts" v1 is in `agent_platform/pulls.py` (`INSTRUCTION`) and `web/src/core/pulls/instruction.ts`; `pr fix-conflicts` and the web's "Fix conflicts" send it as a person's prompt.
- The inventory item GB-47 (`runner-logic-inventory/github-b.md`) says who tells a conflict and when moves to the hub: "the hub orders 'hand this notice to this session now'".
  This decision builds that order for the fix.
- ADR-538 P4 has not landed (task `01a2518c-af98-7b51-808d-c693b4c428b2` is idle without a session on 2026-12-14): the watch runs on the runner device (`agent_runner.github.watch`).
  Everything this decision gives "the device" moves with P4 to the central executor unchanged, as ADR-608's watch does.

## Decision

### 1. Feature switch

- The feature is `auto_fix_conflicts` (`agent_hub.features.AUTO_FIX_CONFLICTS`, a row of `src/agent_hub/features.json`): on in `dev` and `local`, off in `stg` and `prd`.
- While it is off nothing of this decision exists: no route of it, no field in an assignment, a report answer or a link read, no notification kind, no sealed event kind (`KIND_FEATURES`), and the watch works exactly as ADR-608 says.
- The agent tool and the web read the switch from `GET /v1/config` (`features.auto_fix_conflicts`) and hold none of their own.

### 2. Detection (point 1 of the order)

1. The watch of ADR-608 stays the source: a conflict counts only when the watching device reports `conflict` with its key, which it does only after its own merge of the current base tip confirmed it.
   GitHub's unknown `mergeable` stays `checking` with reason `pending`; it is never a conflict and never clean, and it changes neither the stored state nor an order.
2. **Retry until known.**
   The answer of a report carries `again_s` per item: the hub's order to read that link once more that many seconds later, outside the tick.
   The hub sets it for an item reported `checking` with reason `pending` while auto-fix is in effect for the link, at 15, 30 and 60 seconds for the first three such reports in a row (`hub.pr_link_watch.pending_reads`), and then no more: the tick goes on reading it every 120 s until GitHub answers.
   The device carries the order out and decides no time of its own (ADR-820).
3. **After a push to a base.**
   For every stored webhook delivery of event `push` (ADR-798 A1, `agent_hub.webhooks.routes`), the hub sends the content-free hint `pr_watch_now` to every online device that has a link with auto-fix in effect assigned, at most once per device every 30 seconds (`autofix.store.HINT_GAP_S`).
   The device then runs its watch round at once, as if its tick had come.
   The hub cannot tell which link a push concerns (the tag is sealed, 04-crypto.md section 4.11a), so it hints every such device; a round reads an unchanged pull request with `304`.
   Without a hook of the repository's owner the tick (120 s) stays the bound.
4. **A kept or freshly read state.**
   A kept `conflict` is a reported conflict already.
   A fresh read through a device (`pr list --fresh`, `pr show`, the web's "Check again") that finds a conflict where the kept state is not `conflict` makes the client call `POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck` (`wg:write`); the hub then sets the link first in the next assignment (`pr_link_watch.recheck_at`) and hints its watching device.
   The hub never decides on a client's read (E-58): only the watching device's report orders a fix.
   The request is audited `pr.recheck {epoch}`.

### 3. The responsible task (point 2)

The hub decides it in `agent_hub.autofix.store.responsible`, from rows it holds in clear (task IDs, roles, states), for one link `(wg_id, epoch, tag)`:

1. The link's own task (`hub.pr_link.task_id`) while it is open.
   This is the task whose session created the pull request: a device's link replaces a person's (ADR-084 section 1), and a person's link names the task a person said works on it.
2. Else the task of the newest `hub.pr_involvement` row of the link with role `pushed` or `rebased` (ADR-650), if that task is open.
   An older push of another open task does not count: "the task that pushed last".
3. Else none.

There is no further fallback (decision 1 below).
Under the switch, the watching task of a closed task's link (ADR-608 amendment "the bound", point 1, `contexts.watch._WATCHER`) is the task of rule 2 when there is one, so the responsible task's device reads, reports and hands the fix.
Without one the watching task stays as ADR-608 chose it, which tells the conflict as before and gets no order; a confirmed conflict there is `no_task` (section 8).
A link of a closed task with neither an open responsible task nor a watching task of ADR-608 is still read (decision 2).
The hub assigns it for reading only (`auto_fix.read_only` true: no `tell`, no notice, no session start, no order) to the device of the closed task's newest main session, while the task's owner still writes in the workgroup.
That device reads it acting for the owner (ADR-636 `acting.writing_owner`).
A confirmed conflict reported there is the one `no_task` report of section 8.
The assignment item says which case it is (`auto_fix.responsible`: `link_task`, `last_pusher` or `none`).
Involvement rows under another epoch carry another tag of the same pull request, and the hub cannot relate them: the rules read the rows of the link's own epoch and tag.

### 4. The order (points 3 and 4)

A link has auto-fix **in effect** while the switch is on, its setting is `on` (section 7), its task or its watching task is open, it has no outcome and the watch has not reported it `merged`.

On a report of a link with auto-fix in effect, in the same transaction as ADR-608's `_watch` (`agent_hub.autofix.store.decide`, called from `contexts.watch._one` after the merge state was kept):

1. An item `conflict` carries the facts of section 5 (`auto_fix.facts`).
   The hub makes an order (`hub.pr_link_fix`, state `ordered`, a new UUIDv7 `id`) when all of these hold:
   - a responsible task exists and is the watching task (section 3);
   - the facts say the branch is writable (`writable` true);
   - no order of the link with the same `conflict_key` exists whose `cleared_at` is null (point 4: never twice for the same pull request, head and base, until the pull request was read clean in between);
   - no order of the link is open (`ordered`, `handed`) for the same `head_key` - a newer base of the same head waits until that order ended (section 6), because `github.merge_base` merges the newest base tip anyway;
   - for the same `head_key`, the newest order was taken, its turn ended (the session's state after `taken_at` was `idle` or ended), it was ordered at least `SAME_HEAD_S` (3600 s) ago, and the task waits for no person's answer (no open `human.question` or `human.approval` of the task), so a session that waits for a person on that head is not ordered again with every push to the base (decision 4).
2. An open order of the link that was not handed yet and whose key the report replaced is `superseded` by the new one.
3. The answer of the report carries the new order in the item (`auto_fix.order`), and the device carries it out right after the report, as ADR-695's attempt.
   Every later assignment carries the link's open order as well, until its outcome was reported.
4. An item `clean` sets `cleared_at` on every order of the link, and an open order becomes `outdated`.
   An item `merged` or `closed` makes an open order `outdated` too.
5. No responsible task, or a branch that is not writable: no order, but a row in state `blocked` with its `reason` (section 8).

Priority 1 is a field of the order (`priority: 1`), and section 6 says what it means on the device.
The hub has one priority today; the field keeps the contract open for another.

### 5. What the device measures and reports

For an assigned item with `auto_fix.in_effect` true the device (`agent_runner.github.autofix`, called from `watch._link_round`) adds to its report:

- `auto_fix.facts`, with every `conflict`:
  - `head_key`: an HMAC over head and tag under `k_fix_head = HKDF(WK_e, P || "pr-fix-head")` (04-crypto.md section 4.11b, new; `crypto.prnotice.fix_head_key`), so the hub tells "same head, other base" from "other head" without learning either;
  - `writable`: whether `github.merge_base` and `github.push` of the task's identity could write the head branch, read as their pre-checks read it (`agent_runner.github.merge_base` pre-check: head in the repository or on the task's own branch of the identity's fork, the repository list, protected branches, the identity);
  - `unwritable`: when not writable, one of `fork_unwritable`, `branch_protected`, `repo_not_allowed`, `identity`, `not_connected`;
  - `sealed_step`: when not writable, the step that unblocks it, sealed under the workgroup key (04-crypto.md section 4.11b, new label `pr-fix-step`, bound to workgroup, epoch, tag and task): `{reason, url, owner}`, for a fork without the platform's GitHub App the App's install link (`agent_runner.github.reach.install_step`) and the fork's owner.
- `auto_fix.outcome`, for the order the item named: `handed` (with `session_id`), `taken` (its platform prompt was accepted, `watch._accepted`), `outdated` (the read right before the hand-over gave another conflict key, or none), `lost` (the session ended before its agent took it), or `refused` (with the guest's code).

The hub takes an outcome only for an open order of the link (`ordered`, `handed`): `lost` makes the order `ordered` again for the next session (section 6a), audited `lost`; `refused` ends it in state `lost`, audited `lost` with the guest's `code`.

Every fact is a flag, a key or a word: no repository, branch, path or text reaches the hub.
A fact the device cannot read is reported as its failing value (`writable` false with `unwritable` `identity`), never as a pass.

### 6. The hand-over as priority 1 (points 3 and 5)

The device carries an order out (`autofix.carry_out`) only on the same conflict key it reads right before; otherwise it reports `outdated` and the hub decides again on the next report.
It builds the text where the link is opened: the instruction v2 of section 9 for `<owner>/<name>#<n>` with its reason line (head, base branch and base tip).
The prompt ID is derived from the order's ID (`autofix.prompt_id`), so a repeated hand-over is the same prompt and the guest takes it once.

By the state of the task's newest main session:

- `working`, `agent_starting`, `prompt_delivering`: handed to the guest at once with `first: true`.
  The guest's queue (`agent_guest.delivery.Delivery.submit`) puts a `first` prompt behind the prompt it is typing now and ahead of every other waiting one.
  The guest tells the agent with its next tool answer to end its turn (#498, `agent_guest.waiting`): the session finishes the step it is in, never in the middle of a tool call.
- `idle`, `suspended`: handed at once with `first: true`, resumed when suspended (`watch._hand`).
  Unlike a notice it does not yield to a person's waiting prompt (`watch._waits` does not apply): it waits for the deliverer's lock instead of skipping the round, and the deliverer (`agent_runner.prompts.deliver`) registers no person's prompt for a session while a priority-1 platform prompt of it is handed and not accepted (`runner.platform_prompt.priority`).
  The person's prompt follows right after the fix's turn, in its own order.
- `failed`, `stopped`, `stopping`: nothing is handed; the device reports `lost` for a handed order, and the hub wakes the task (section 6a).

The device also writes the chat entry of point 8 (section 10) with the hand-over.
While an order of the link is open, the device hands neither the keeper's nor the watch's conflict notice for it, and the keeper's candidate of that link carries no conflict notice (`watch.extra`): one prompt per conflict.
The first report of a conflict on a link with auto-fix in effect waits for the hub's answer before the watch tells it.
If the answer orders the fix, the order is the only prompt; otherwise the next round tells the conflict as ADR-608 says, one tick later.
The order's ID is a UUIDv7, from which the prompt ID is derived.
A taken order counts as told for ADR-608 (`told_session_id`, the hub's `told_key`), so `untold` and `blocked/conflict_untold` see it.

#### 6a. Wake (point 5)

A task whose newest main session ended while an order of it is `ordered` (never handed, or `lost`) is woken by the hub like a person's prompt would wake it (`agent_hub.autofix.store.wake`, from the report and from the job of section 11):

- the hub starts a new main session of the open task (`contexts.watch._start` with the new reason `platform_conflict_fix`, one of `prompts.RETRY_REASONS`, so it takes over the prompts its predecessor did not deliver), also after a person's stop and after a failure HOT-51 would not retry, because a person's prompt starts one then too;
- at most once per link and `head_key` (`hub.pr_link_fix.started_session_id`): a session the hub started for an order of the same head that ended without taking it is not followed by another start, so a failing task never loops; the order then is `blocked` with reason `wake_failed` and reported (section 8);
- a credit, budget or quota stop holds the new session as it holds a person's prompt;
- a closed task is never woken (ADR-608 section 4).

The new session's device gets the order in its next assignment and hands it as above, before the prompts the session took over.
A live session on a device that is away is not woken: the failover of ADR-087 moves it, and the order follows the newest main session.

### 7. Opt-out per pull request (point 7)

- The setting is a record of the platform per link, `hub.pr_link_auto_fix (wg_id, epoch, tag, setting, set_by, set_at)`, with `setting` `on` or `off`; a link without a row is `on`.
- A person sets it with `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` `{setting}` (`auth=browser`, `wg:write`; `agent_hub.autofix.routes`), from the agent tool (`pr auto-fix <pull> on|off`) or the web's pull request view.
  A session's request is refused (`forbidden`): a session neither switches it on nor off.
- `off` takes effect with the next report: no new order, an open order not handed yet becomes `outdated`, and a handed one runs to its end.
  ADR-608's telling applies to such a link as before.
- Every change is audited `pr.auto_fix_setting {epoch, setting}`; the row is updated in place and never deleted (E-66).
- The owner's exclusions DFXswiss/agent#842 and DFXswiss/agent#947 are set `off` by a person with the agent tool once the feature is on in an environment; no list of pull requests is built into the code.

### 8. What cannot be done (point 6)

A `blocked` row carries `reason`: `fork_unwritable`, `branch_protected`, `repo_not_allowed`, `identity`, `not_connected` (from the facts), `no_task` (no open responsible task) or `wake_failed` (section 6a).
The hub tells a person once per link, `head_key` and reason, never in a loop (`hub.pr_link_fix.notified_at`; a new head is a new occasion):

- the notification kind `pr.conflict_unfixable` (`agent_hub/autofix/notification_kinds.py`, feature `auto_fix_conflicts`, preference key `conflict_fixes`, `ref` `<reason>:<row ID>:`, `detail {order_id, reason}`), written by `agent_hub.notifications.work.notify`;
- to the responsible task's assignee, else its owner; for `no_task` to the assignee, else the owner, of the link's own task, which the row names;
- the client opens the row's `sealed_step` and shows the step (for a fork: install the App on the fork's owner, with the install link), and the task's pull request view shows the same.

A blocked conflict is still told by ADR-608 to the watching task's session, as before.

### 9. The instruction text v2

`agent_runner.github.fix_instruction.INSTRUCTION` holds the text, version 2; `agent_platform.pulls` imports it and `web/src/core/pulls/instruction.ts` is its twin, kept equal by a test.
`pr fix-conflicts` and the web's "Fix conflicts" send v2 without the last line; the hub's order carries the last line.

```text
Platform instruction "fix merge conflicts" (v2, priority 1) for pull request {repo}#{number}:
0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until step 9.
1. Call github.merge_base with {"repo": "{repo}", "number": {number}}.
2. If the result says up_to_date, say so and go on with step 9.
3. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.
4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; remove every conflict marker; record a decision for every conflict without markers.
5. Run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a review, and fix what the merge broke before you commit.
6. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same branch.
7. The merge commit is a new head: repeat the reviews the repository's rules require for it (a new Review 1 comment for the new head before any CI of it), as for every new head.
8. Never merge, close or force-push the pull request; if a resolution needs a decision of a person, ask with human.question and wait for the answer.
9. Then go back to the work you were doing before this instruction.
Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head {head_sha} (order {order_id}).
```

`{base_sha}` and `{head_sha}` are the first 12 characters of the commits; `INSTRUCTION_VERSION` becomes 2.

### 10. Visible (point 8)

- **Chat**: with the hand-over the device writes a sealed task event of the new kind `pr.fix_instruction` through its outbox (`POST /v1/device/outbox`), sealed under the workgroup key like the session's other events: `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2, priority: 1, session_id}`.
  The kind is a row of `agent_hub.features.KIND_FEATURES` for `auto_fix_conflicts`.
  The web's chat and `agent-platform task follow` show it as one line: "agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for owner/name#n: head abc123, base develop at def456".
- **Audit** on the task, `pr.auto_fix {epoch, event, order_id, reason, code}` (`code` the guest's refusal of an order that ends `lost`, else null) with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified` (`agent_hub.audit.actions`, `detail_schemas`).
- **Link reads**: `GET /v1/workgroups/{wg}/pr-links`, the single link read and the `link` of the involvement read (`contexts.store`, `contexts.routes`, `contexts.involvement`, beside `auto_merge`) carry `auto_fix {setting, effective, state, reason, last_ordered_at, order}`.
  `effective` says whether it is in effect, `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`, `reason` that of a blocked state, `last_ordered_at` when it last fired and `order {id, state, at}` the newest order.
  The stream frame `pr_watch` carries `auto_fix` as well.
- **Agent tool**: `pr show` and `pr list` print `auto_fix` and `auto_fix_line` (`Auto-fix: on - last sent 2026-12-14 10:02 UTC`), `pr auto-fix <pull> on|off [--wg]` sets it, and the guide's pull request section documents both.
- **Web**: the pull request row (`web/src/ui/pulls/PullRow.tsx`) shows the line and, for a person with `wg:write`, the switch (`web/src/ui/pulls/AutoFix.tsx`, `web/src/core/pulls/autoFix.ts`), beside auto-merge; a blocked state shows the opened step.

### 11. Hub job

`autofix.sweep` (every 60 seconds, `agent_hub/autofix/jobs.py`) wakes the tasks of section 6a whose device does not report (an ended session on a device that is away) and writes the notifications of section 8 that a report could not write (a task row another writer held).
It takes its rows `FOR UPDATE SKIP LOCKED` in the lock order of ADR-608 (the task's prompt lock, the link's row, the audit lock) and never waits for a row.

### 12. Data, contracts, metric

- Hub migration, series `hub`, an ID: `python scripts/new_migration.py hub pr_auto_fix --purpose "auto-fix of conflicts: setting, orders, retries"`, with `-- requires: 20261212151132_pr_watch_bound`.
  It adds the table `hub.pr_link_auto_fix` (section 7).
  It adds the table `hub.pr_link_fix (id, wg_id, epoch, tag, task_id, conflict_key, head_key, state, reason, priority, session_id, started_session_id, sealed_step, ordered_at, handed_at, taken_at, ended_at, cleared_at, notified_at)`.
  It adds the table `hub.pr_link_watch_hint (device_id, hinted_at)`, the time of the last hint `pr_watch_now` per device (section 2 point 3).
  It adds the columns `hub.pr_link_watch.pending_reads` and `recheck_at`, and the kind `pr.conflict_unfixable` to `notification_kind_check`.
  The tables are named `pr_link_*`, as the schema allows a pull-request word only in a table of an opaque link (`tests/platform/hub/test_schema.py`).
- Runner migration (series `runner`, an ID): the column `runner.platform_prompt.priority` and the continuation cause `conflict_fix` (`agent_runner.credentials.acting.CAUSES`).
- The hub deletes nothing of it (E-66): an order ends by its state, a setting changes in place.
- Contracts: `contracts/api/objects.json` (`pr_watch_item.auto_fix`, `pr_watch_report_item.auto_fix`, `pr_link.auto_fix`, `notification_kind`), `enums/auto-fix-states.json`, `enums/auto-fix-reasons.json` and the change note `contracts/changes/PR-AUTO-FIX.md`.
- Specifications: 03-api.md section 6.1, 04-crypto.md section 4.11b (the labels `pr-fix-head` and `pr-fix-step`) and 05-runner.md section 11.5.
- Metric `agent_auto_fix_total{event}`.

### 13. The wire shapes

Parts B, C and D build against these shapes; `contracts/changes/PR-AUTO-FIX.md` and `contracts/api/objects.json` hold them exactly.
Every field below exists only while the switch is on.

- Assignment item of `GET /v1/device/pr-watch`: `auto_fix {in_effect, read_only, responsible, order}`, present for a link with auto-fix in effect and for a read-only link (section 3).
  `responsible` is `link_task`, `last_pusher` or `none`; `order` is `{id, conflict_key, head_key, priority, state}` with `state` `ordered` or `handed`, or null.
- Report item of `POST /v1/device/pr-watch`: `auto_fix {facts, outcome}`, only for an item whose assignment carried `auto_fix`.
  `facts` is `{head_key, writable, unwritable, sealed_step}` or null; `outcome` is `{id, outcome, session_id, code}` or null, `outcome` one of `handed`, `taken`, `outdated`, `lost`, `refused`.
- Answer item: `auto_fix {state, reason, order, again_s}` for a found item whose assignment carried `auto_fix`; `again_s` is 15, 30, 60 or null (section 2).
- Link reads and the frame `pr_watch`: `auto_fix {setting, effective, state, reason, last_ordered_at, order, step}`; `order` is `{id, state, at}` or null, `step` is `{task_id, sealed}` for a blocked state with a sealed step, else null.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` takes `{setting}` and answers the link's `auto_fix`; `POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck` takes `{}` and answers `{recheck_at}`.
- The device hint `pr_watch_now` `{type}` has no content.
- The order states are `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost` and `blocked` (`enums/auto-fix-states.json`); the reasons are those of section 8 (`enums/auto-fix-reasons.json`).

## Decisions on the open points (2026-12-14)

The main session of the task decided the points the draft left open; the sections above follow them.

1. **Responsible task**: the literal rule of section 3 - the link's own task (role `created`) if open, else the task of the newest `pushed` or `rebased` involvement row if that task is open, else no task (`no_task`, section 8).
   There is no further fallback.
2. **A closed task's link without an open responsible task** is still read for detection: the hub assigns it for reading only (no `tell`, no session start) to the device of the closed task's newest main session, acting for the task owner while the owner still writes in the workgroup (ADR-636 `acting.writing_owner`).
   A confirmed conflict there produces the one `no_task` report.
3. **Report recipient**: the task's assignee, else its owner; for `no_task` the assignee, else the owner, of the link's own task.
4. **Same head, new base**: a new order only after the previous order was taken and its turn ended, never while the task waits for a person's answer (an open `human.question` or `human.approval`), and at most once per hour per pull request and head.
5. **Wake**: start the session like a person's prompt, also after a person's stop or a failure HOT-51 would not retry, at most one start per pull request and head; then `blocked` with reason `wake_failed`, reported once.
6. **A stalled session** is a device that is away: the failover of ADR-087 handles it, and there is no extra mechanism.
7. **The instruction text v2** replaces v1 for every sender (a person's "Fix conflicts", `pr fix-conflicts`, the hub's order); the hub's order adds the reason line (pull request, head, base).

## Work breakdown

Four parts with disjoint files; the interfaces are sections 4 to 10 above.
Each part adds its tests in the same change; the integration tests run against a real PostgreSQL and mock GitHub, the guest and the hub as CONTRIBUTING.md requires.

### Part A: hub (store, migration, routes, job)

- Files: `src/agent_hub/features.py` and `features.json`, `src/agent_hub/autofix/` (new: `store.py`, `routes.py`, `jobs.py`, `notification_kinds.py`).
- Files it changes besides: `src/agent_hub/contexts/watch.py`, `contexts/store.py`, `contexts/routes.py`, `contexts/involvement.py`, `src/agent_hub/sessions/prompts.py` (the reason), `src/agent_hub/webhooks/routes.py` (the hint), `src/agent_hub/audit/actions.py` and `detail_schemas.py`.
- Also: the hub migration, `contracts/` and `docs/platform/spec/03-api.md`.
- Test of detection: only a confirmed `conflict` orders; a `checking` report with reason `pending` makes no order and gets `again_s` 15, 30 and 60, then none.
- Test of the responsible task: the link's task open; closed with an open last pusher; closed with a closed last pusher and an older open pusher gives none and `no_task`.
- Test of no repeats: the same key twice; the same key after `clean` again; a new base on the same head while handed; after the turn ended, within and after `SAME_HEAD_S`; a new head.
- Test of the wake: failed, stopped by a person, a second start refused for the same head, `wake_failed` reported once.
- Test of the report: `fork_unwritable` once per head, again for a new head, never in a loop.
- Test of the opt-out: `off` outdates an open order, a session's request is refused, the audit.
- Test of the switch: off means no route, no field and the watcher of ADR-608; the recheck route and the push hint with its gap.

### Part B: device (runner and guest)

- Files: `src/agent_runner/github/autofix.py` (new), `src/agent_runner/github/fix_instruction.py` (new), `src/agent_runner/github/watch.py`, `src/agent_runner/crypto/prnotice.py`.
- Files it changes besides: `src/agent_runner/prompts/deliver.py`, `src/agent_runner/credentials/acting.py`, `src/agent_guest/delivery.py` with the guest's prompt route, the runner migration.
- Also: `docs/platform/spec/04-crypto.md`, `docs/platform/spec/05-runner.md`, and the allow-lists of `tests/platform/runner_decisions/` only where an existing item's name moves.
- Test of the facts: writable; a fork without the App with the sealed install step; a protected branch; no identity.
- Test of the carry-out: on the same key it hands, on another it reports `outdated`.
- Test of priority 1: ahead of a person's waiting prompt in an idle and in a working session, behind the prompt being typed.
- Test of the rest: `lost` when the session ends before taking it; no keeper or watch notice while an order is open; the chat event and its seal; `again_s` and `pr_watch_now` carried out; an older guest without `first` fails visibly.

### Part C: agent tool and guide

- Files: `src/agent_platform/pulls.py` (`pr auto-fix`, `auto_fix` and `auto_fix_line` in `pr show`/`pr list`, the recheck call after a fresh read, v2 from `fix_instruction`), the renderer of `task follow` for `pr.fix_instruction`, `src/agent_platform/guide.md`, `docs/platform/spec/11-agent-access.md`.
- Tests: the command against a hub double for on, off, a refusal and an older hub (`404`); the fields and the line in `pr show` and `pr list`; the recheck sent only when the fresh read and the kept state differ; the v2 text with and without the reason line; the chat line.

### Part D: web

- Files: `web/src/core/pulls/instruction.ts` (v2), `web/src/core/pulls/autoFix.ts` (new), `web/src/ui/pulls/AutoFix.tsx` (new), `web/src/ui/pulls/PullRow.tsx`, the chat renderer of `pr.fix_instruction` in `web/src/core/chat/`, the strings of both languages.
- Tests: the switch for a writer and none for a reader, the line, a blocked state with its opened step, the frame `pr_watch` updating the row, the chat line, the twin test of the instruction text; no client decides a state (`web/tests/core/database-truth.test.ts`).

Part A goes first with the contracts; B, C and D build against them in parallel.

## Consequences

- A conflicting head of a task's pull request is fixed before the session's other work, and the reviews run again on the merge commit as the repository's rules require.
- One more prompt type jumps the queue of a person's prompts; it is the only one, and a person switches it off per pull request.
- The GitHub cost grows by the early re-reads of an unknown state (at most three per link and conflict) and the rounds hinted after a push to a base.
- Until ADR-538 P4 the reads and the hand-over run on the runner device as ADR-608's watch does; P4 moves them unchanged.

## Alternatives

- **The hub sends the prompt itself:** it cannot write `<owner>/<name>#<n>` (the link is sealed) and cannot sign a person's prompt; rejected.
- **Keep the notice and only reword it:** a notice still yields to a person's prompt and waits for the turn's end; the owner asked for priority 1; rejected.
- **Wake only where HOT-51 would:** the owner asked that the instruction starts the session like a person's prompt; the start is bounded per head instead.
- **Read the state from webhooks alone:** the hub cannot map a delivery to a sealed link, and the webhook gives no `mergeable`; the hook only hints, the watch reads.
