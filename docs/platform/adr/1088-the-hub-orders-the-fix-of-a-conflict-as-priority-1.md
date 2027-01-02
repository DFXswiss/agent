# ADR-1088: The hub orders the fix of a merge conflict as priority 1

Status: Proposed (2026-12-14); amends [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (with both amendments), [ADR-084](084-fix-conflicts-by-merge-commit.md) section 3 (the instruction text v2) and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) (the responsible task).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone - no platform commit lands on a task branch, the conflict notice the context names as `keeper.TEXTS` `CONFLICT` is the conflict watch's `watch.NOTICE`, and where the device's hand-over below holds back "the keeper's nor the watch's" notice,
only the watch's is left; the keeper's migration note is the refusal text of `github.merge` (`github.migration_note`), and the transfer kinds `keeper_export` and `keeper_import` are refused.
Amended on 2026-12-24 by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (addenda "The hub leads every pull request" and "A draft without a change stands still for nobody"):
while the switch `hub_leads_pulls` is on, a conflict the coordinator orders, or ordered on this head before, gets no order here; every other conflict is ordered as below, and the coordinator waits for an order that stands here instead of giving its own.
Amended on 2026-12-28 by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (addendum "Whether the hub leads is a setting of the workgroup"):
the point above holds where the setting `hub_leads` of the workgroup of the pull request's responsible task is on; a pull request without a responsible task is not led, so its conflict is ordered as below; the switch `hub_leads_pulls` is gone.
A conflict the coordinator ordered on a head while the setting was on gets no order here after the setting goes off either; every new conflict of a workgroup whose setting is off is ordered as below.
Amended on 2026-12-31 by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (addendum "The way back"):
where another open task in the mode drives the pull request, because the responsible one is closed, out of the mode or missing, the workgroup of the driving task decides, and its conflict gets no order and no `no_task` report here.
The same holds for a head whose conflict job a session still works on after its task left the mode or was closed.
Amended on 2027-01-02 (#5760): an order is made once per conflict, which is the pull request on one head until a clean read, and none is made for a conflict a session of the task was told of otherwise (sections 4, 6 and 7, decision 4).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: Behind the feature switch `auto_fix_conflicts`, the hub turns a conflict of a task's pull request into an order.
  It reads the conflict from its own central pull request state (no device reads GitHub for it), picks the responsible task and orders the platform instruction "fix merge conflicts" (v2) for that task's newest main session, once per pull request and head commit until the pull request was read clean.
  The hub builds the instruction text itself; the device of the session only hands it over as priority 1: ahead of every waiting prompt, after the step the session is in.
  A task that is not running is woken like a person's prompt would wake it; a branch the task cannot write and a pull request without an open responsible task are reported once per head to a person, with the step that unblocks it.
  A person switches it off and on per pull request; the task's chat, `pr show` and the web's pull request row show it.

The owner's order of 2026-12-14 is the task "Hub: resolve merge conflicts of task pull requests automatically, as priority 1", in eight points that sections 2 to 10 take in their order.
In short: the hub notices that a linked pull request turned conflicting and sends the existing instruction "fix merge conflicts" to the responsible task as priority 1, never twice for the same pull request and head, and never beside a notice of the same conflict.
It wakes a task that is not running, reports what cannot be done, and a person can switch it off per pull request; the owner excluded DFXswiss/agent#842 and DFXswiss/agent#947.
(Numbered after its pull request, `adr/README.md`.)

The owner's decision of 2026-12-14, verbatim except for the organization's name: "the hub itself keeps the complete, current state of every pull request of the [organization's] core repositories (task 01a273cf builds it; webhooks and reconciliation at the hub, no device reads GitHub for it).
Build the automatic conflict resolution of #1088 on that central state, and coordinate the interface with task 01a273cf."

## Context

ADR-608 made every session on a conflicting pull request learn of its conflict.
It tells, it does not order.
Its notice says "if this task still works on the pull request, fix them now, as part of your work" (`agent_runner.github.keeper.TEXTS`, `CONFLICT`).
A person's prompt that waits comes first (`agent_runner.github.watch._waits`), and a working session takes the notice after its turn.
So a conflict waits behind the work the session is doing, and the head of the pull request stays unmergeable for that time.

What exists and what this decision builds on:

- The hub's central pull request state ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), task `01a273cf`, owner decision 2026-12-14): the hub receives GitHub's webhooks of every core repository of `docs/a38.md`, reconciles them by its own reads and keeps per pull request its current state in its database, in the clear.
- The hub already starts a session of a task whose session ended (`contexts.watch._wake`, `_start`).
- The hub already decides per link for auto-merge and lets the device carry it out (ADR-695 section 10): this decision follows that pattern, with the decision wholly at the hub.
  Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device carries out an auto-merge any more; the hub's merge executor merges.
- The platform instruction "fix merge conflicts" v1 is in `agent_platform/pulls.py` (`INSTRUCTION`) and `web/src/core/pulls/instruction.ts`; `pr fix-conflicts` and the web's "Fix conflicts" send it as a person's prompt.
- The guest queue takes a prompt `first: true` (`agent_guest.delivery.Delivery.submit`).
- The inventory item GB-47 (`runner-logic-inventory/github-b.md`) says who tells a conflict and when moves to the hub: "the hub orders 'hand this notice to this session now'".
  This decision builds that order for the fix.
- The links of tasks to pull requests (`hub.pr_link`, `hub.pr_involvement`) carry an opaque tag under the workgroup key (04-crypto.md sections 4.11a, 7); the hub cannot compute it from a repository and number it reads itself.

## Interface with the hub's central pull request state

This decision reads ADR-1137's central state (migration `20261214110324_core_pulls`) and writes nothing of it.
ADR-1137's read functions, `agent_hub.pulls.read` (`summary`, `pulls`, `pull`, `changes`), answer its section-7 routes per organization and filter, formatted for clients; this side has a different job and reads ADR-1137's tables through an adapter of its own, `agent_hub.autofix.core_state.CoreState`, behind the port `agent_hub.autofix.pulls.PullState`, and adds nothing to that module.
The adapter maps rows by pull request ID to the port's `Pull` with consistency and liveness, and reads the change feed after auto-fix's last decision (`decided_at`), the conflicts in that order, the task links with their roles, and `elsewhere` by operation.
The hub binds the adapter at its start (`pulls.bound`); the unit suites bind the double `tests/platform/hub/autofix/pulls_double.py`, and while nothing is bound auto-fix acts on nothing and the hub logs that once.

### I-1. A pull request

- The row: `core_pull` with its `core_repo` and the listed `core_branch` of its base.
- `repo` is `core_repo.full_name` (lower case), `repo_id` its `github_id`, `head_ref` `head`, `base_ref` `base`, `version` and `synced_at` the row's `read_at` (ADR-1137 keeps no version).
- `wg_id`: ADR-1137 keeps no workgroup; this side takes the workgroup of the task of the pull request's newest task link (I-3), and a pull request without one has none (an admin of the organization sets it, section 7; `404` means only that the central state does not hold the pull request in the organization).
- Fork, head owner and maintainer edits: ADR-1137 keeps none, so every head counts as no fork (I-6).
- Clients name a pull request by repository and number, which they hold in the clear (they open a link's sealed body); the hub finds it by `(full_name, number)` in the organization (`find`).
  No link tag of a task is mapped to a pull request.

### I-2. The merge state and consistency

- ADR-1137 never stores GitHub's `UNKNOWN`: it keeps the last answer (`clean`, `conflict`) with the head and base it was computed for (`mergeable_head_sha`, `mergeable_base_sha`) and `mergeable_current` (false while a newer head or base waits for GitHub, also after a push to the base).
- This side reads `conflict` or `clean` only while `mergeable_current` is true and `mergeable_head_sha` is the current head, else `unknown`; a commit of 64 characters (a SHA-256 repository) is `unknown` too, because an order names commits of 40.
- `base_sha` is the head of the listed `core_branch` of the base while the state is current, else `mergeable_base_sha` (amended by #4601).
  `mergeable_base_sha` is the base GitHub records with the pull request, which does not follow the branch: compared with the tip, it left every conflict of a pull request opened before the last push unordered.
  Every move of a base, delivered or found by the reader, ends the currency of the state, so a current state holds for the listed head.
- The base tip is the head of the listed `core_branch` of the base, else (a base ADR-1137 lists no branch of) `mergeable_base_sha` while it is current; there it only names the order and is no proof of the tip.
- A row is **consistent** while it is `open`, its merge state is not `unknown` and `base_sha` is the base tip; a row that is not consistent changes nothing here, neither an order nor a clearing.
- Reading again and reacting to a push are ADR-1137's; this decision neither reads GitHub nor hints a device for it.

### I-3. The tasks of a pull request

- ADR-1137's `core_pull_task` rows (task, role, source `operation` or `title`, time) are the pull request's task links (`tasks_of`).
- The responsible task of section 3 is computed over them; a pull request without a task link is never ordered and never reported.

### I-4. The signal

- ADR-1137 has no in-process signal; its change feed is `core_pull_change`.
- The sweep of section 11 reads it every 60 seconds (`changed`): a pull request with a change of the kinds `opened`, `merged`, `closed`, `reopened`, `head`, `mergeable` or `task` after this side's last decision of it is decided first, the oldest change first.
- The consumer reads the current row (`pulls`), never the change's values, and decides as if for the first time (section 4, the unique no-repeat key).

### I-5. The reads

`agent_hub.autofix.pulls.PullState`: `pulls(ids)`, `conflicting(limit)` (open, `conflict`, current, the one decided longest ago first), `changed(since, limit)`, `tasks_of(ids)`, `find(org, refs)`, `installed(app_slug, owner_ids)` and `elsewhere(pull_id, operation_ids)`; each runs in the caller's transaction and writes nothing.
`elsewhere` answers the operations a `core_pull_task` row names for another pull request (section 8).

### I-6. The App on a fork's owner

- ADR-1137 keeps neither a fork's owner nor the installations of the platform's App `dfx-agent`: `installed` answers null (not known) for every owner, so `fork_unwritable` is never decided before an order.
- A fork is learnt from the session's own refusal instead (section 8); the step then carries the install link only where the owner is known.

### I-7. The feature switches

- This decision stays behind its own switch `auto_fix_conflicts` (section 1).
- It acts only on a pull request whose repository is live: listed (`unlisted_at` null), readable (`read_error` null) and its reader `ok`; `throttled` and `not_configured` change nothing.
- Without rows of ADR-1137's reader, the adapter finds nothing and auto-fix orders nothing; it never falls back to a device's read.

## Decision

### 1. Feature switch

- The feature is `auto_fix_conflicts` (`agent_hub.features.AUTO_FIX_CONFLICTS`); where it is on is a row of `src/agent_hub/features.json`.
- While it is off nothing of this decision exists: no route of it, no field in an assignment or a pull request read, no notification kind, no sealed event kind (`KIND_FEATURES`), and ADR-608's watch works exactly as it says.
- The agent tool and the web read the switch from `GET /v1/config` (`features.auto_fix_conflicts`) and hold none of their own.

### 2. Detection (point 1 of the order)

1. The source is the hub's central pull request state (interface above); no device reads GitHub for this decision, and no client's read decides (E-58).
2. A pull request is in scope while it is `open`, its repository is live (I-7), and a task is linked to it (I-3, ADR-1137's `core_pull_task`); a pull request no task is linked to is never ordered and never reported.
3. A conflict counts only on a consistent row (I-2) with `mergeable` `conflict`; `unknown` never counts and never clears.
4. Retrying an unknown state and reacting to a push are the central state's (I-2); this decision neither reads again nor hints a device.
5. The decider runs in the sweep of section 11 on the change feed of I-4 (ADR-1137's `core_pull_change`) and over the consistent conflicts (`agent_hub.autofix.detect`).

### 3. The responsible task (point 2)

The hub decides it in `agent_hub.autofix.store.responsible`, over the pull request's task links of the central state (I-3, ADR-1137's `core_pull_task`), by the owner's rule:

1. The task of the newest link with role `created`, if that task is open.
2. Else the task that pushed last, the task of the newest link with role `pushed`, `rebased` or `resolved_conflicts` (`store.PUSHED_ROLES`), if that task is open.
3. Else none: `no_task` and the report of section 8, bound to the task of the newest link with role `created` (the pull request's owner), also when that task is closed.
   Without such a link it is bound to the task of the newest link with role `pushed`, `rebased` or `resolved_conflicts`.
   With neither (or a task the hub does not hold) it is bound to no task: the hub audits `no_task` once per pull request and head and tells nobody.

An older link of the same role never stands in for a newest one whose task is closed, and reading, commenting, reviewing, adopting or asking makes no task responsible.
There is no further fallback (decision 1 below).

### 4. The order (points 3 and 4)

A pull request has auto-fix **in effect** while the switch is on, its setting is `on` (section 7), and it is in scope (section 2).

On every decision (`agent_hub.autofix.store.decide(connection, pull)`, called by the signal's worker and the sweep, the pull request's advisory lock tried and its row in `hub.pr_fix_state` taken `FOR UPDATE SKIP LOCKED`, so a decider never waits and the holder decides):

1. A consistent `conflict` makes an order (`hub.pr_fix`, state `ordered`, a new UUIDv7 `id`) when all of these hold:
   - a responsible task exists (section 3);
   - the branch is not known to be unwritable (section 8);
   - no order of the pull request with the same `head_sha` exists whose `cleared_at` is null, whatever its `base_sha` and however it ended after its hand-over (point 4: never twice for the same conflict);
     a commit of the base makes no new order, and it neither ends nor renews the open one, because `github.merge_base` merges the newest base tip anyway;
     the unique index `pr_fix_once (pull_id, head_sha, base_sha) WHERE cleared_at IS NULL AND state <> 'blocked'` guards against a concurrent decision (a blocked row is no order and holds no key);
     an order that ends (`outdated`, `superseded`) before it was handed was never sent and is cleared with its end (`store.end` sets `cleared_at`), so it uses up nothing;
   - no session of the responsible task was told of this conflict by the conflict watch of its device (ADR-608 section 7) or by the guard of open pull requests (ADR-1517) in the last hour (`store._told_otherwise`), where what the watch told of an earlier head is none of this conflict;
     an order no device got yet ends `outdated` then, so a notice and an order never both reach a session for one conflict;
   - for a conflict that came back on the same head after a clean read, the newest order a session took was ordered at least `SAME_HEAD_S` (3600 s) ago, its turn ended (the order's turn of section 8) and the task waits for no person's answer (no open `human.question` or `human.approval` of the task, decision 4).
   A conflict that stays although its order reached the session is told again by the guard of open pull requests alone (ADR-1517 section 14), never by a second order.
2. An open order (`ordered` or `handed`) of another head is `superseded` by the new one, or `outdated` when there is no new one, so a pull request never has two open orders.
3. A consistent `clean` sets `cleared_at` on every order of the pull request, and an open order becomes `outdated`.
   `merged` or `closed` makes an open order `outdated` too.
4. No responsible task, or a branch known to be unwritable: no order, but a row in state `blocked` with its `reason` (section 8).

Priority 1 is a field of the order (`priority: 1`), and section 6 says what it means on the device.
The hub has one priority today; the field keeps the contract open for another.

### 5. The text, built by the hub

The hub builds the instruction text (section 9) when it makes the order, from the central state in the clear: repository, number, base ref, base and head commit, the order's ID.
It stores it with the order (`hub.pr_fix.text`), in the clear like the state it is made of.
No device measures facts, seals a step or builds a text any more.

### 6. The hand-over as priority 1 (points 3 and 5)

The hub hands an order to the device of the responsible task's newest main session:

- `GET /v1/device/fix-orders` answers the device the open orders of the sessions it runs: `{id, task_id, session_id, priority, prompt_id, text, chat, rehand_after_s, hold_s}` (section 13); the hub sends the content-free hint `fix_order_now` to that device when it makes or re-opens an order.
- The prompt ID is derived by the hub from the order's ID and the session's ID (`agent_hub.autofix.delivery.prompt_id`, a UUIDv7 with the order's time and bits of SHA-256 over both IDs), so a repeated hand-over to the same session is the same prompt and the guest takes it once, and a new session of the same order gets a prompt ID of its own.
- The hub sets both times of the hand-over on the order, the device sets none (E-76): `rehand_after_s` (300 s, `agent_hub.autofix.store.REHAND_AFTER_S`), after which an order an idle or suspended session left untaken (the guest withdrew it) is handed again, and `hold_s` (900 s, `store.HOLD_S`), how long a person's prompt not handed yet waits behind a handed order that is not accepted.
- The device (`agent_runner.github.autofix.deliver`) hands the text, unchanged, by the state of the session:
  - `working`, `agent_starting`, `prompt_delivering`: to the guest at once with `first: true`.
    The guest's queue (`agent_guest.delivery.Delivery.submit`) puts a `first` prompt behind the prompt it is typing now and ahead of every other waiting one.
    The guest tells the agent with its next tool answer to end its turn (#498, `agent_guest.waiting`): the session finishes the step it is in, never in the middle of a tool call.
  - `idle`, `suspended`: at once with `first: true`, resumed when suspended (`watch._hand`).
    Unlike a notice it does not yield to a person's waiting prompt: it waits for the deliverer's lock instead of skipping the round, and the deliverer (`agent_runner.prompts.deliver`) registers no person's prompt for a session while a priority-1 platform prompt of it is handed and not accepted, until the end of the order's `hold_s` (`runner.platform_prompt.priority` and `hold_until`).
    The person's prompt follows right after the fix's turn, in its own order.
  - `failed`, `stopped`, `stopping`: nothing is handed; the device reports `lost`, and the hub's sweep wakes the task (section 6a).
- `POST /v1/device/fix-orders/{id}` takes the outcome `handed` (with `session_id`), `taken` (its platform prompt was accepted, `watch._accepted`), `lost` (the session ended before its agent took it) or `refused` (with the guest's code).
  The hub takes an outcome only for an open order and only for the session it was handed to: `session_id` must be the task's newest main session or the session the order names, else `400 request_invalid` at `/session_id`.
  `lost` makes the order `ordered` again for the next session, audited `lost`, and marks it never checked (`checked_at` null), so the next pass of the sweep (section 11) looks at it first and wakes the task (section 6a).
  The request itself starts no session (ADR-1191 section 4: a session start is no work of a 100 ms call); it sends `fix_order_now` to the device of the newest main session, which fetches the order at once when that session runs.
  While the pull request is no longer in effect (section 7) `lost` ends the order `outdated` instead.
  `refused` ends it in state `lost`, audited `lost` with the guest's `code`.
  The audit rows of an outcome are appended last, so the request holds the global audit lock only from its append to its commit.
- Before the hand-over the device asks nothing of GitHub; the hub outdates an order whose head moved (section 4 point 2) and the device's next fetch no longer lists it.

The device also writes the chat entry of point 8 (section 10) with the hand-over.
The hub cannot read which pull request a link names (I-1), so it marks no link: each item of ADR-608's assignment carries `auto_fix {open, fixing}`, whether the watching task has an order that is open or taken while its turn runs, and the pull requests (`owner/name#n`) of those orders (`store.fixing`).
The device opens the link's sealed body and hands neither the keeper's nor the watch's conflict notice only for a link whose pull request an open order names (its `chat {repo, number}`, the same as in `fixing`; `watch.extra`): one prompt per conflict, and every other link of the task is told as before.
The order and the watch share the conflict's row on the device (`runner.branch_keeper.order_prompt_id`), so an order whose conflict the watch told already is not handed, and the watch tells none an order told, also after the order ended.
A clean read that only the hub kept ends the told state for the order too, so after a restart of the device an order for a conflict that returned on the same head is handed.
For such a link the device reports `told_session_id` with the session that took the order (ADR-608's report), so `untold` and `blocked/conflict_untold` see it; the hub writes and deletes no link notice of its own (E-66).

#### 6a. Wake (point 5)

A task whose newest main session ended while an order of it is `ordered` (never handed, or `lost`) is woken by the hub like a person's prompt would wake it (`agent_hub.autofix.wake`, only from the job of section 11; a device's `lost` re-opens the order and the next pass wakes the task, within a minute):

- the hub starts a new main session of the open task (`contexts.watch._start` with the reason `platform_conflict_fix`, one of `prompts.RETRY_REASONS`, so it takes over the prompts its predecessor did not deliver), also after a person's stop and after a failure HOT-51 would not retry, because a person's prompt starts one then too;
- at most once per pull request and `head_sha` (`hub.pr_fix.started_session_id`, decision 5): once the hub started a session for an order of that head, it starts no other one for that head, whether or not the started session took its order, so a failing task never loops; the order then is `blocked` with reason `wake_failed` and reported (section 8), and no new order is made for that head;
- a credit, budget or quota stop holds the new session as it holds a person's prompt;
- a closed task is never woken (ADR-608 section 4).

The new session's device gets the order on its next fetch and hands it as above, before the prompts the session took over.
A live session on a device that is away is not woken: the failover of ADR-087 moves it, and the order follows the newest main session.

### 7. Opt-out per pull request (point 7)

- The setting is a record of the platform per pull request, `hub.pr_fix_setting (pull_id, setting, set_by, set_at)`, with `setting` `on` or `off`; a pull request without a row is `on`.
- A person sets it with `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` `{setting}` (`auth=browser`, `wg:write` on the pull request's workgroup, I-1; `agent_hub.autofix.routes`), from the agent tool (`pr auto-fix <owner/name#n> on|off`) or the web.
  A pull request the central state holds and no task is linked to yet has no workgroup: an admin of the organization (`org:admin`) sets it, so the opt-out is stored before the first order exists.
  Once a task is linked, `wg:write` on the workgroup of its newest task link applies; since 2026-12-29 an admin also sets it by the role while that workgroup is not archived ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), amendment of that day).
  A member without the right is `403 forbidden`, and a pull request the central state does not hold in the organization is `404 not_found`.
  A person who is no active member of the organization gets `404 not_found` for every pull request, so the answer never tells them whether one exists.
  A session's request is refused (`forbidden`): a session neither switches it on nor off.
- `off` takes effect at once: no new order, an open order not handed yet becomes `outdated` (and, never sent, cleared: section 4), and a handed one runs to its end.
- `on` again takes effect with the next decision (the sweep of section 11): a conflict that is still open is ordered again, also on the same head, unless an order of that head was handed before or its session was told otherwise (section 4).
  ADR-608's telling applies to such a pull request as before.
- Every change is audited `pr.auto_fix_setting {pull_id, setting}`; the row is updated in place and never deleted (E-66).
- The owner's exclusions DFXswiss/agent#842 and DFXswiss/agent#947 are set `off` by a person with the agent tool once the feature is on in an environment; no list of pull requests is built into the code.

### 8. What cannot be done (point 6)

A `blocked` row carries `reason`:

- `fork_unwritable`: before ordering when the central state knows the head is a fork and `installed("dfx-agent", head_owner_id)` is false (I-6, never today);
  after the order when the session's own `github.merge_base` or `github.push` of the order's turn was refused `repo_read_only` or `repo_not_accessible` (`store.FORK_CODES`: the platform cannot write the branch), the code kept in `error_code`;
- `branch_protected`, `repo_not_allowed`, `identity`, `not_connected`, `merge_unsupported`: the session's own `github.merge_base` or `github.push` of the order's turn ended with that error code.
  The hub reads the code from the task's operation rows (type, state and error code are in the clear, 04-crypto.md section 7): the first such operation of the session the order was handed to, from `handed_at` to the end of the order's turn.
  The window starts at the hand-over, not at `taken_at`: the device reports `taken` with its next fetch, up to two minutes after the session accepted the prompt, and a refusal of `github.merge_base` comes within seconds.
  The order's turn is the session's first turn begun with a platform prompt (a `working` transition with reason `platform_prompt`) at `handed_at` or at most `store.TURN_SKEW_S` (60 s) before it, because the device hands before it reports `handed`; it ends with the session's next turn-ending state (`store.turn_end`), so a turn the hand-over interrupted is not taken for it.
  The same end decides "its turn ended" of section 4 and the `fixing` list of section 6.
  An operation a task link of the central state names for another pull request (`core_pull_task.operation_id` with another repository or number, `pulls.PullState.elsewhere`) is no refusal of the order; a refused operation's parameters are sealed and only a registered involvement names its pull request, so an operation named for no pull request counts.
  It needs no device and no GitHub read; no new order is made for that head (also not for a new base of it), and a new head is ordered again;
- `no_task` (no open responsible task) and `wake_failed` (section 6a).

The hub tells a person once per pull request, `head_sha` and reason, never in a loop (`hub.pr_fix.notified_at`; a new head is a new occasion):

- the notification kind `pr.conflict_unfixable` (`agent_hub/autofix/notification_kinds.py`, feature `auto_fix_conflicts`, preference key `conflict_fixes`, `ref` `<reason>:<order ID>:<pull ID>`, `detail {order_id, pull_id, reason}`), written by `agent_hub.notifications.work.notify`;
  the central state's per-person notices (task `01a273cf`) show "could not be delivered" from this kind and do not add their own;
- an order that ends `lost` with a `refused` outcome is reported the same way with reason `undelivered`;
- to the responsible task's assignee, else its owner; for `no_task` to the assignee, else the owner, of the task section 3 binds it to (the newest `created` link's task, also when closed, else the newest `pushed`, `rebased` or `resolved_conflicts` link's task); with neither nobody is told, and the hub audits `no_task` once per pull request and head;
- the step that unblocks it is the hub's, in the clear: for `fork_unwritable` the install link of the App on the fork's owner (`https://github.com/apps/<slug>/installations/new/permissions?target_id=<head_owner_id>`, the slug `agent_hub.autofix.pulls.APP_SLUG`, the one I-6 names) where the owner is known;
  else, and for the other reasons, the reason alone with the matching text of the client.

A blocked conflict is still told by ADR-608 to the watching task's session, as before.

### 9. The instruction text v2

The text, version 2, lives three times, because no package may import another's (`test_import_boundaries`) and `agent_core` takes nothing new (`test_legacy_untouched`): the hub's `src/agent_hub/autofix/instruction.py` (the order's text), `src/agent_runner/github/fix_instruction.py` (the agent tool's `pr fix-conflicts` through `agent_platform.pulls`) and `web/src/core/pulls/instruction.ts`.
`tests/platform/test_fix_instruction_twins.py` keeps them one text: the two Python modules are byte-equal below their docstrings, and the web's lines, version, shown characters and reason line are the same text.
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
8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both sides and the repository, record it in the pull request and go on; where the sides exclude each other, keep what the newest order of a person decided. Ask nothing and leave no conflict to a person.
9. Then go back to the work you were doing before this instruction.
Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head {head_sha} (order {order_id}).
```

`{base_sha}` and `{head_sha}` are the first 12 characters of the commits; `INSTRUCTION_VERSION` becomes 2.

Changed by [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) (2026-12-23): step 8 reads "Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both sides and the repository, record it in the pull request and go on; ask with
human.question and the reason order_conflict only when it would change the core the person decided." in all copies (`tests/platform/test_fix_instruction_twins.py`); the version stays 2, since only the meaning of step 8 narrows and the protocol between hub, tool and web is unchanged.
Changed by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (2026-12-26, amended 2026-12-27): step 8 names neither a question nor an open step, the session decides itself, in all copies; the version stays 2 for the same reason.
The text block above carries the current step 8 (since #2542).

**Version 3** (2026-12-27, [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)): step 7 orders no new review for a merge that conflicted in nothing but CSV files.
`INSTRUCTION_VERSION` becomes 3, and `body_pr_fix_instruction` and its readers take 2 and 3, because older lines of a chat and a device before the change name 2.
Wherever this decision names version 2 (v2), version 3 is sent now.
Every copy sends this text, and `web/tests/core/pulls/address.test.ts` compares the web's copy with it:

```text
Platform instruction "fix merge conflicts" (v3, priority 1) for pull request {repo}#{number}:
0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until step 9.
1. Call github.merge_base with {"repo": "{repo}", "number": {number}} yourself, at once; never leave the merge to a subagent whose turn still runs, because an instruction reaches it only when that turn ends.
2. If the result says up_to_date, say so and go on with step 9.
3. If it is refused with workspace_dirty, neither wait nor discard anything: commit and push files that are finished work of this pull request and call it again; for any other files start a new subagent (subagent.request) at once, whose empty workspace takes steps 1 to 5 under the rules of step 8 and which then ends its turn with the pushed SHA as its answer. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.
4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; remove every conflict marker; record a decision for every conflict without markers.
5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same branch, both at once and before any test: the base moves while a test run waits. Then tell a subagent that works on this branch that the branch moved (subagent.instruct); for the new subagent of step 3 the session that started it does this.
6. After the push run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a review, and repair what the merge broke in a further commit; the subagent of step 3 does this only as the next instruction of the session that started it.
7. The merge commit is a new head. When nothing conflicted, or only Markdown and CSV files did, and nothing else was changed by hand, order no new review and post none: agent.dfx.swiss compares the two heads itself and keeps the reviews, and only the checks of the new head have to be green. Repeat the reviews the repository's rules require for a new head only when anything else changed, or when agent.dfx.swiss asks for one.
8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both sides and the repository, record it in the pull request and go on; where the sides exclude each other, keep what the newest order of a person decided. Ask nothing and leave no conflict to a person.
9. Then go back to the work you were doing before this instruction.
Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head {head_sha} (order {order_id}).
```

Changed by [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) (2026-12-27): step 7 names Markdown files beside CSV files, in all copies; the version stays 3, since only the meaning of the step widens.
Changed by the amendment of 2026-12-27 below: steps 1, 3, 5 and 6 make the repair start at once and push the merge before the tests, in all copies; the version stays 3, since only the meaning of these steps changes.

### 10. Visible (point 8)

- **Chat**: with the hand-over the device writes a sealed task event of the kind `pr.fix_instruction` through its outbox (`POST /v1/device/outbox`), sealed under the workgroup key like the session's other events: `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2, priority: 1, session_id}`, taken from the order the hub handed.
  The kind is a row of `agent_hub.features.KIND_FEATURES` for `auto_fix_conflicts`.
  The web's chat and `agent-platform task follow` show it as one line: "agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for owner/name#n: head abc123, base develop at def456".
- **Audit** on the task, `pr.auto_fix {pull_id, event, order_id, reason, code}` with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified` (`agent_hub.audit.actions`, `detail_schemas`).
- **Reads**: `agent_hub.autofix.store.states(connection, pull_ids)` answers `auto_fix {setting, effective, state, reason, last_ordered_at, order, step}` per pull request.
  The clients read it by repository and number, several at once: `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner/name#n>` (`org:member`, `store.by_ref`), for the pull requests of the links they show; the link reads carry nothing of auto-fix.
  `effective` says whether it is in effect, `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`, `reason` that of a blocked state, `last_ordered_at` when it last fired, `order {id, state, at}` the newest order and `step {reason, url}` the unblocking step of a blocked state.
- **Agent tool**: `pr show` and `pr list` print `auto_fix` and `auto_fix_line` (`Auto-fix: on - last sent 2026-12-14 10:02 UTC`), `pr auto-fix <owner/name#n> on|off` sets it, and the guide's pull request section documents both.
- **Web**: the pull request row (`web/src/ui/pulls/PullRow.tsx`) shows the line and, for a person with `wg:write`, the switch (`web/src/ui/pulls/AutoFix.tsx`, `web/src/core/pulls/autoFix.ts`); a blocked state shows its step.

### 11. Hub job

`autofix.sweep` (every 60 seconds, `agent_hub/autofix/jobs.py`) decides every consistent conflicting pull request of `conflicting()` and every pull request with an open order (a lost signal, another hub process).
It also wakes the tasks of section 6a (the only place that wakes them: also those whose device reported `lost`) and reads the operation outcomes of section 8; a person is told in the transaction that blocks the order, so the job has no notification left to write.
Each pull request and each order is a transaction of its own, after a short transaction that reads the candidates of the path, so the pass holds a pull request's lock only as long as one decision (section 14).
Each of these transactions tries the pull request's lock and takes its rows `FOR UPDATE SKIP LOCKED` (the task's prompt lock and row are tried too), so it never waits for a lock.
It holds its audit rows (`store.Decision.held`) and appends them last; the global audit lock is only tried (`audit.chain.try_audit_lock`, moved there from `store` by #2058), right before that append, or - for a wake - right before the new session is created and audited, after the placement's reads (`contexts.watch._start`'s `placed`).
So the step holds the audit lock only from there to its commit, never during its reads, its decision or the placement; when another transaction holds it, the step's transaction is rolled back and the pass ends at once, and the next pass takes the same items again (the oldest first).
It takes at most `SWEEP_LIMIT` (200) rows per path and pass, and each path orders its rows in SQL so that no row starves the others:

- the changed and conflicting pull requests and those with an open order, the one decided longest ago first (`hub.pr_fix_state.decided_at`, which every decision moves; a pull request never decided, or only held for a wake or a read, carries the epoch and comes first);
- the `ordered` orders to wake, the one checked longest ago first (`hub.pr_fix.checked_at`, set when the pass checked it; never checked first, then by `ordered_at`);
- the taken orders to read for a refusal, the one checked longest ago first (`checked_at`, then `taken_at`); an order whose turn ended without a refusal is settled (`settled_at`), stays `taken` and is never read again, while an order whose turn's own operation was refused leaves `taken` for `blocked` with its reason (section 8, `blocked.refusals`);
- an order whose pull request is no longer in effect ends `outdated` (audited), one whose pull request the central state no longer knows too.

### 12. Data, contracts, metric

- Hub migration `20261214082911_pr_auto_fix`, series `hub`; it names pull requests of ADR-1137's `hub.core_pull` by ID without a foreign key and so requires none of its migrations:
  - `hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at)` (section 7);
  - `hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, priority, text, session_id, started_session_id, error_code, ordered_at, handed_at, taken_at, ended_at, cleared_at, notified_at, checked_at, settled_at)` with the unique index `pr_fix_once` (section 4); `task_id` is null only on a `no_task` row bound to no task (section 3, CHECK `pr_fix_task`);
  - `hub.pr_fix_state (pull_id, org_id, version, decided_at)`: the newest `read_at` of the `core_pull` row decided, the lock row of section 4;
  - the kind `pr.conflict_unfixable` in `notification_kind_check`, built on the newest migration that changes that constraint.
- Runner migration (series `runner`, an ID): the cause `fix_order` and the columns `priority`, `handed_at` and `hold_until` of `runner.platform_prompt`.
- The hub deletes nothing of it (E-66): an order ends by its state, a setting changes in place.
- Contracts: `contracts/api/objects.json` (`fix_order`, `fix_order_outcome`, `auto_fix`, `notification_kind`), `enums/auto-fix-states.json`, `enums/auto-fix-reasons.json` and the change note `contracts/changes/PR-AUTO-FIX.md`.
- Specifications: 02-data-model.md (the three tables), 03-api.md sections 4.6 and 6.1 (the read, the setting and the device routes), 04-crypto.md section 7 (`hub.pr_fix.text`, `head_sha`, `base_sha` and `base_ref` in the clear, by the owner's decision of 2026-12-14 that the hub keeps the pull requests of the core repositories in the clear, ADR-1137), 05-runner.md section 11.5.
- Metric `agent_auto_fix_total{event}`.

### 13. The wire shapes

Parts build against these shapes; `contracts/changes/PR-AUTO-FIX.md` and `contracts/api/objects.json` hold them exactly.
Every field below exists only while the switch is on.

- `GET /v1/device/fix-orders` answers `{orders: [{id, task_id, session_id, priority, prompt_id, text, chat, rehand_after_s, hold_s}]}`; an order with any field missing or malformed is not handed:
  - `id` and `prompt_id` UUIDv7s; `task_id` and `session_id` UUIDs; `priority` 1; `text` the hub-built instruction (not empty);
  - `chat` `{repo, number, head_sha, base_ref, base_sha}` for the sealed chat event: `repo` `<owner>/<name>`, `number` at least 1, both commits 40 lower-case hex characters, `base_ref` a valid branch name;
  - `rehand_after_s` and `hold_s` whole seconds from 1 to 86400.
- The device hint `fix_order_now` `{type}` has no content.
- `POST /v1/device/fix-orders/{id}` takes `{outcome, session_id, code}` and answers `{state}`:
  - `outcome` one of `handed`, `taken`, `lost`, `refused`, and `session_id` the order's session with every outcome;
  - `code` the guest's refusal code with `refused` (`guest_unsupported` for an older guest without `first`, `prompt_id_reused` when another session of the device holds the prompt ID), null otherwise;
  - the device sends each outcome once per order and takes a refusal (`4xx`) as told.
- ADR-608's assignment item of `GET /v1/device/pr-watch` carries `auto_fix {open, fixing}` and nothing else: `fixing` a list (possibly empty) of `<owner>/<name>#<number>`, the pull requests of the watching task's orders that are open (`ordered`, `handed`) or taken while their turn runs (`store.fixing`, section 6), and `open` true exactly while `fixing` is not empty (`contexts.watch`).
  The device holds back a link's conflict notice only for the pull request named in an open order's `chat {repo, number}`.
- `auto_fix` is `{setting, effective, state, reason, last_ordered_at, order, step}`; `order` is `{id, state, at}` or null, `step` is `{reason, url}` or null, `url` `https://…` (the install link of the App) or null.
- `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<number>` (`org:member`, `pull` 1 to 50 times, the `#` sent as `%23`) answers `{items: [{pull, auto_fix}]}` in the order asked, `pull` as `<owner>/<name>#<number>` in lower case, `auto_fix` null for a pull request the central state does not hold in the organization; a malformed or missing `pull` is `400 request_invalid` at `/pull`.
- `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` (`wg:write` on the workgroup of the newest task link, or `org:admin` while that workgroup is not archived or no task is linked; persons only) takes `{setting}` and answers the pull request's `auto_fix`; an unknown pull request is `404 not_found`, a session's request `403 forbidden`.
- The PUT and `POST /v1/device/fix-orders/{id}` answer `503 unavailable` with `Retry-After: 1` while another transaction holds the pull request longer than `store.LOCK_WAIT_MS` (section 14); nothing was taken, and the device reports the outcome again with its next fetch.
- The link rows (the list, the single link read and the `link` of the involvement reads) and the frame `pr_watch` carry nothing of auto-fix: the clients name each link's pull request by repository and number from its opened body and read or set it with the two routes above.
- The notification `pr.conflict_unfixable` names the task (`task_id`); its step is read with the pull request's `auto_fix`.
- The order states are `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost` and `blocked` (`enums/auto-fix-states.json`); the reasons are those of section 8 (`enums/auto-fix-reasons.json`).

### 14. Every call within 100 ms (ADR-1191)

The four routes of this decision and the changed read of `GET /v1/device/pr-watch` (its `auto_fix`) are calls with the full duty of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 6; none of them is a call of a kind its section 5 names.
`GET /v1/orgs/{org}/pulls/auto-fix` reads at most 50 pull requests by key: the central state's rows by repository and number, `hub.pr_fix_setting` by its primary key and the newest order per pull request by the index `pr_fix_pull`.
`GET /v1/device/fix-orders` reads the open orders (`ordered`, `handed`, by the partial index `pr_fix_open`) with each one's newest main session, at most 100.
The read behind `auto_fix.fixing` of `GET /v1/device/pr-watch` (`store.fixing`) reads only the orders of the watching task that are open or taken and not settled (`settled_at IS NULL`), by the partial index `pr_fix_task_unsettled`: a taken order whose turn ended is settled by the sweep and never read again, so the read does not grow with the orders a task took over time.
The PUT and `POST /v1/device/fix-orders/{id}` wait for the pull request's advisory lock and its decision row at most `store.LOCK_WAIT_MS` (50 ms) together (`lock_timeout` of these two statements, restored afterwards); after that they answer `503 unavailable` with `Retry-After: 1`, as other requests of the hub refuse a held lock (`agent_hub.workflows.status`), and change nothing.
Every other holder of these locks is one short transaction: a decision of one pull request, one item of the sweep or another such request.
No request of this decision starts a session: a device's `lost` re-opens the order and the sweep wakes the task (section 6a).
The PUT and `POST /v1/device/fix-orders/{id}` append their audit rows last (`store.Decision.held`), so each holds the global audit lock, which every write of the hub takes with its audit row, only from its append to its commit.
The sweep (section 11) runs one transaction per pull request and per order and takes the global audit lock only for its append, or for a wake from the session's creation, to its commit (section 11); the test `tests/platform/hub/autofix/test_autofix_timing.py` measures that hold for decide and wake steps at the volume of its routes and holds it below 100 ms.
The write audit of the two writing routes waits for that audit lock like every write of the hub; that wait is a place of ADR-1191 section 9, and this decision adds no holder of it beyond one such append.
The pull request that brings this decision names the figures of each route and of every path of an outcome (`handed`, a repeated `handed`, `taken`, `lost`, `refused`), measured as ADR-1191 section 2 says.

## Decisions on the open points (2026-12-14)

The main session of the task decided the points the draft left open; the sections above follow them.

1. **Responsible task**: the owner's rule of section 3 - the task with role `created` if open, else the task that pushed last (the newest `pushed`, `rebased` or `resolved_conflicts` row) if open, else no task (`no_task` and the report, section 8).
   There is no further fallback.
2. **A closed task's link without an open responsible task**: the central state reads it anyway, so no device of the closed task needs an assignment; a consistent conflict there produces the one `no_task` report.
3. **Report recipient**: the task's assignee, else its owner; for `no_task` the assignee, else the owner, of the task of the pull request's newest `created` link (the pull request's owner), also when that task is closed.
   Without a `created` link it is the task of the newest `pushed`, `rebased` or `resolved_conflicts` link; with neither, nobody is notified and the hub audits `no_task` once per pull request and head.
   A link by reading, commenting or asking never makes a task the recipient.
4. **Same head** (as amended on 2027-01-02): a new base makes no new order.
   A conflict that came back after a clean read is ordered again only after the previous order was taken and its turn ended, never while the task waits for a person's answer (an open `human.question` or `human.approval`), and at most once per hour per pull request and head.
5. **Wake**: start the session like a person's prompt, also after a person's stop or a failure HOT-51 would not retry, at most one start per pull request and head; then `blocked` with reason `wake_failed`, reported once.
6. **A stalled session** is a device that is away: the failover of ADR-087 handles it, and there is no extra mechanism.
7. **The instruction text v2** replaces v1 for every sender (a person's "Fix conflicts", `pr fix-conflicts`, the hub's order); the hub's order adds the reason line (pull request, head, base).
8. **GitHub's answer decides**: a consistent `conflict` of the central state counts without a merge of a device (a device's confirmation would need a device that reads GitHub); a wrong conflict costs one turn that ends with `up_to_date` (instruction step 2).
9. **In the clear**: the order's `text`, `head_sha`, `base_sha` and `base_ref` are stored in the clear, decided by the owner's decision of 2026-12-14 that the hub keeps the pull requests of the core repositories in the clear (ADR-1137); 04-crypto.md section 7 lists them.

## Amendment of 2026-12-27: the repair starts at once

The case is DFXswiss/agent#3035 on 2026-12-27 (times in UTC):

- 17:44:42: the order is recorded, and 25 seconds later the main session ends its turn for it.
- The session leaves the merge to the subagent that wrote the branch.
  That subagent's turn waits for test runs, and an instruction of a parent reaches a subagent only when its turn ends (`agent_runner.subagents.turns`, `HANDABLE`).
- 17:51:00: the session's own `github.merge_base` is refused `workspace_dirty`, because old uncommitted files lie in its workspace.
- 17:52:55: a new subagent with an empty workspace starts, and at 17:58:33 it pushes the merge.
- By 17:59 `develop` has moved, and the pull request conflicts again.

So eight of the fourteen minutes passed before the merge began.
The text of the order changes in these points, in all copies of section 9:

1. The session that gets the order calls `github.merge_base` itself at once and never leaves the merge to a subagent whose turn still runs (step 1).
2. On `workspace_dirty` it neither waits nor discards (step 3).
   Finished work of the pull request it commits and pushes, as the refusal says; for any other files a new subagent with an empty workspace takes the merge at once.
   That subagent works under the rules of step 8 as well: it never merges, closes or force-pushes the pull request.
   Uncommitted files stay where they are: `discard: true` is no way to start the merge sooner, and the condition for it stands in ADR-084, as ADR-2911 changed it.
3. The resolved merge is committed and pushed before any test, and a subagent that works on the branch is told that the branch moved (step 5).
   A new subagent of step 3 cannot instruct that one, so it ends its turn with the pushed SHA as its answer, and the session that started both tells it.
   The base moves while a test run waits, and then the merge is stale before it is pushed.
4. The targeted tests run after the push, and a repair is a further commit (step 6).
   A new subagent of step 3 runs them only as the next instruction of the session that started it, because its answer reaches that session only when its turn ends.

No rule of the repository asks for tests before the merge commit: `images/harness/topics/tests.md` asks for them before Review 1, and a pull request is merged only with its reviews and green checks of exactly its head.
`github.commit` still refuses conflict markers, an undecided conflict and a secret, and `github.push` still moves the branch fast-forward only.
The conflict jobs of the coordinator (`agent_hub.coordinator.texts`) say the same.

## Consequences

- A conflicting head of a task's pull request is fixed before the session's other work, and the reviews run again on the merge commit as the repository's rules require.
- One more prompt type jumps the queue of a person's prompts; it is the only one, and a person switches it off per pull request.
- No device reads GitHub for this decision; its cost at GitHub is the central state's.
- Detection is as fresh as the central state: a webhook and one re-read of GitHub's mergeable after a push.
- The hub holds the order's text, its commits and base branch in the clear, as it holds the pull requests of the core repositories by the owner's decision of 2026-12-14 (ADR-1137).

## Alternatives

- **The device watch of ADR-608 as the source**: it reads GitHub on the devices, which the owner's decision of 2026-12-14 ends for the pull request state; rejected.
- **The device builds the text**: it needs no fact the hub lacks any more, and keeping it there keeps a device in the decision; rejected.
- **Keep the notice and only reword it:** a notice still yields to a person's prompt and waits for the turn's end; the owner asked for priority 1; rejected.
- **Wake only where HOT-51 would:** the owner asked that the instruction starts the session like a person's prompt; the start is bounded per head instead.
- **A device confirms GitHub's conflict by its own merge**: it brings back a device that reads GitHub; a wrong conflict costs one short turn instead (decision 8).
- **Map a link's tag to a pull request at the hub, or match an order to a link by its task**: the tag is opaque under the workgroup key, and a task can watch several pull requests, so marking every link of the task would silence a conflict of another one; the clients and the device name the pull request by repository and number instead (sections 6 and 13).
