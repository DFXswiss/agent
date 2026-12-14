# ADR-1088: The hub orders the fix of a merge conflict as priority 1

Status: Proposed (2026-12-14); amends [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (with both amendments), [ADR-084](084-fix-conflicts-by-merge-commit.md) section 3 (the instruction text v2) and [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md) (the responsible task).
Reworked the same day onto the hub's central pull request state of task `01a273cf` (an amendment of [ADR-1035](1035-central-repository-overview.md)).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: Behind the feature switch `auto_fix_conflicts`, the hub turns a conflict of a task's pull request into an order.
  It reads the conflict from its own central pull request state (no device reads GitHub for it), picks the responsible task and orders the platform instruction "fix merge conflicts" (v2) for that task's newest main session, once per pull request, head commit and base commit.
  The hub builds the instruction text itself; the device of the session only hands it over as priority 1: ahead of every waiting prompt, after the step the session is in.
  A task that is not running is woken like a person's prompt would wake it; a branch the task cannot write and a pull request without an open responsible task are reported once per head to a person, with the step that unblocks it.
  A person switches it off and on per pull request; the task's chat, `pr show`, the repository overview and the web show it.

The owner's order of 2026-12-14 is the task "Hub: resolve merge conflicts of task pull requests automatically, as priority 1", in eight points that sections 2 to 10 take in their order.
In short: the hub notices that a linked pull request turned conflicting and sends the existing instruction "fix merge conflicts" to the responsible task as priority 1, never twice for the same pull request, head and base.
It wakes a task that is not running, reports what cannot be done, and a person can switch it off per pull request; the owner excluded DFXswiss/agent#842 and DFXswiss/agent#947.
(Numbered after its pull request, `adr/README.md`.)

The owner's decision of 2026-12-14, verbatim: "the hub itself keeps the complete, current state of every pull request of the DFX core repositories (task 01a273cf builds it; webhooks and reconciliation at the hub, no device reads GitHub for it).
Build the automatic conflict resolution of #1088 on that central state, and coordinate the interface with task 01a273cf."
The first version of this ADR detected the conflict through the device watch of ADR-608 and sealed every fact; section "Interface with the hub's central pull request state" and the rework below replace that.

## Context

ADR-608 made every session on a conflicting pull request learn of its conflict.
It tells, it does not order.
Its notice says "if this task still works on the pull request, fix them now, as part of your work" (`agent_runner.github.keeper.TEXTS`, `CONFLICT`).
A person's prompt that waits comes first (`agent_runner.github.watch._waits`), and a working session takes the notice after its turn.
So a conflict waits behind the work the session is doing, and the head of the pull request stays unmergeable for that time.

What exists and what this decision builds on:

- The hub's central pull request state (task `01a273cf`, owner decision 2026-12-14): the hub receives GitHub's webhooks of every core repository of `docs/a38.md`, reconciles them by its own reads and keeps per pull request its current state in its database, in the clear.
  On 2026-12-14 it is being designed; this ADR proposes the interface it consumes (next section).
- The hub already starts a session of a task whose session ended (`contexts.watch._wake`, `_start`).
- The hub already decides per link for auto-merge and lets the device carry it out (ADR-695 section 10): this decision follows that pattern, with the decision wholly at the hub.
- The platform instruction "fix merge conflicts" v1 is in `agent_platform/pulls.py` (`INSTRUCTION`) and `web/src/core/pulls/instruction.ts`; `pr fix-conflicts` and the web's "Fix conflicts" send it as a person's prompt.
- The guest queue takes a prompt `first: true` (part B of the first version, `agent_guest.delivery.Delivery.submit`).
- The inventory item GB-47 (`runner-logic-inventory/github-b.md`) says who tells a conflict and when moves to the hub: "the hub orders 'hand this notice to this session now'".
  This decision builds that order for the fix.
- The links of tasks to pull requests (`hub.pr_link`, `hub.pr_involvement`) carry an opaque tag under the workgroup key (04-crypto.md sections 4.11a, 7); the hub cannot compute it from a repository and number it reads itself.

## Interface with the hub's central pull request state

This section is the contract between this decision and the central state of task `01a273cf`.
Both sides build against it in parallel; this side tests against a fake of the read functions below (`tests/platform/hub/autofix/pulls_double.py`), the other side tests that its store answers the same shapes.
Names of modules and tables are a proposal; the central state's pull request may rename them, and this side follows the names it merges.
Fields marked "needed" are what this decision reads; the central state may keep more.

### I-1. The stored fields per pull request (needed)

One current row per pull request (`hub.pull`, updated in place, its history append-only in `hub.pull_change`, I-4; nothing deleted, E-66):

- `id` (UUIDv7, the hub's pull request ID, stable for the pull request's life), `org_id`, `wg_id` (the workgroup the core repository belongs to, which decides who reads it and who may switch auto-fix, section 7);
- `repo` (`<owner>/<name>` as GitHub spells it), `repo_id` (GitHub's repository database ID), `number`;
- `state`: `open`, `closed` or `merged`, with `ended_at` and `merged_by` (GitHub login) for an ended one;
- `draft`;
- `head_repo` (`<owner>/<name>`, null when GitHub reports the head repository deleted), `head_owner_id` (GitHub's account ID of its owner), `head_is_fork` (`head_repo` is not `repo`), `maintainer_can_modify`;
- `head_ref`, `head_sha` (40 hex characters);
- `base_ref`, `base_sha`: the base tip that GitHub's mergeable answer of this row refers to (I-2);
- `mergeable`: `conflict`, `clean` or `unknown`, and `mergeable_at`: the time the hub read GitHub's computed answer (null while `unknown`);
- `updated_at` (GitHub's), `synced_at` (the newest time the hub confirmed the row against GitHub, by a webhook's re-read or the reconciliation), `version` (raised by one with every write of the row).

Per repository: `hub.repo_branch (repo_id, ref, sha, at)`, the tip of each base branch as the hub knows it, and `live`: true while the repository's reconciliation ran within twice its interval.

### I-2. The rules of `mergeable` (needed)

1. GitHub's `UNKNOWN` (or a `null` mergeable of the REST answer) is stored as `unknown`, never as `conflict` or `clean`.
2. The reconciliation re-reads every open pull request whose `mergeable` is `unknown` until GitHub answers it (proposal: after 5, 15, 30 and 60 seconds, then with every reconciliation round).
3. `mergeable`, `head_sha` and `base_sha` of a row are written together from the same read, so `mergeable` always refers to that head and that base tip.
4. A push to a branch (the `push` webhook or a reconciliation that finds a new tip) writes `hub.repo_branch` and sets `mergeable` `unknown` (with `mergeable_at` null) on every open pull request whose `base_ref` is that branch, in the same transaction, and queues their re-read under rule 2.
5. A new head (`synchronize`, a reconciliation that finds another `head_sha`) does the same for that pull request.
6. A change of the base branch (`edited` with `changes.base`) does the same and writes the new `base_ref`.

This decision acts on a row only when it is **consistent**: `state` `open`, `mergeable` not `unknown`, and `base_sha` equals the tip of `base_ref` in `hub.repo_branch`.
A row that is not consistent changes nothing here, neither an order nor a clearing.

### I-3. The tasks of a pull request (needed; a decision of the owner, D-1)

The hub cannot relate a pull request it reads to the sealed links of tasks.
The central state therefore needs a mapping from a link to the pull request:

- `hub.pr_link_pull (wg_id, epoch, tag, pull_id, origin, at)`: the link `(wg_id, epoch, tag)` names the pull request `pull_id`.
- A device that registers a link or an involvement row of a pull request of a core repository (it holds the repository and number in the clear) writes the mapping in the same request.
- For the links that exist already, the hub assigns the unmapped links of a workgroup to a device that holds the workgroup key; it opens the sealed body (04-crypto.md section 4.11a), recomputes the tag and answers `pull_id` for the repository and number, through the central state's lookup by `(repo_id, number)` or `(repo, number)`.
  This device reads no GitHub.
- The hub cannot check a mapping (it cannot compute the tag); a mapping has the trust of the link it maps, the same device's word.
- The sealed link rows stay as they are; the mapping adds, for core repositories only, the relation "this link is that pull request" in the clear.

This is a new row of 04-crypto.md section 7 that the owner's decision does not name by itself: the hub then knows in the clear which task works on which pull request of a core repository.
The responsible task (section 3) is computed over the links the mapping names, with the shared rule `agent_hub.contexts.responsible` (pull request #1116).

### I-4. The change feed (needed)

- `hub.pull_change (seq, pull_id, version, kinds, head_sha, base_sha, mergeable, at)`, append-only, one row per write of a pull request, `kinds` a set of `opened`, `reopened`, `closed`, `merged`, `draft`, `head`, `base` (base ref or base tip), `mergeable`.
- After the commit of a write, the hub process that wrote it calls the in-process signal `agent_hub.pulls.signals.changed(pull_ids)` (the pattern of `agent_hub.repos.signals`); subscribers run off the request path on one worker and must not block.
- Ordering: per pull request by `version`, strictly rising; across pull requests there is no order.
- Delivery: the signal is at most once and only in the writing process; the feed is complete; this decision does not rely on `seq` being gapless (a concurrent transaction may commit a lower `seq` later).
- Idempotency is this side's: the consumer reads the current row (I-5) for each signalled `pull_id`, never the change's values, and decides as if for the first time (section 4, the unique no-repeat key); a sweep every 60 seconds over the consistent conflicting rows covers a lost signal and every other process (section 11).

### I-5. The read functions (needed, Python)

The module is `agent_hub.pulls.store` (proposal); every function runs inside the caller's connection and transaction and writes nothing.

```python
@dataclass(frozen=True)
class Pull:
    id: UUID
    org_id: UUID
    wg_id: UUID
    repo: str
    repo_id: int
    number: int
    state: str  # open | closed | merged
    draft: bool
    head_repo: str | None
    head_owner_id: int | None
    head_is_fork: bool
    maintainer_can_modify: bool
    head_ref: str
    head_sha: str
    base_ref: str
    base_sha: str
    mergeable: str  # conflict | clean | unknown
    mergeable_at: datetime | None
    base_tip: str | None  # hub.repo_branch.sha of base_ref
    live: bool  # the repository's reconciliation is current
    updated_at: datetime
    synced_at: datetime
    version: int


def pulls(connection: Connection, ids: Iterable[UUID]) -> dict[UUID, Pull]: ...
def conflicting(connection: Connection, *, limit: int) -> list[Pull]: ...  # open, consistent, mergeable conflict
def pull_of_link(connection: Connection, links: Iterable[tuple[UUID, int, str]]) -> dict[tuple[UUID, int, str], UUID]: ...
def links_of(connection: Connection, ids: Iterable[UUID]) -> dict[UUID, list[tuple[UUID, int, str]]]: ...
def installed(connection: Connection, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]: ...
def subscribe(callback: Callable[[Sequence[UUID]], None]) -> None: ...  # agent_hub.pulls.signals
```

`installed` answers whether the platform's GitHub App `dfx-agent` is installed on an account: true, false, or null when the hub does not know it (I-6).

### I-6. The App on a fork's owner (needed for section 8)

- The central state keeps `hub.github_installation (app_slug, owner_id, owner_login, installed, at)` from the `installation` and `installation_target` deliveries of the `dfx-agent` App, and from a read of the App's installations at start and with every reconciliation.
- It needs the App's own deliveries at the hub (the App's webhook address) or the App's key for the list read; which one is a decision of the owner (D-3).
- Until the hub knows it, `installed` answers null, and section 8 learns a fork it cannot write from the session's refusal instead.

### I-7. The feature switches

- This decision stays behind its own switch `auto_fix_conflicts` (section 1).
- It acts only on a pull request whose repository is `live` (I-1); a repository whose reconciliation stopped makes no new order, clears nothing and changes no open order.
- When the central state is off or absent in an environment, `auto_fix_conflicts` does nothing there (the hub logs it once at start); it never falls back to a device's read.

### I-8. The mapping onto ADR-1137 as merged

ADR-1137 (task `01a273cf`, migration `20261214110324_core_pulls`) is merged; its module has no read functions, so this side reads its tables in an adapter of its own, `agent_hub.autofix.core_state.CoreState`, and adds nothing to that module.
The port `agent_hub.autofix.pulls` binds the adapter at the hub's start (`pulls.bound`); I-1 to I-7 above are the proposal, and where ADR-1137 differs, this mapping holds.

- **I-1 fields**: `core_pull` with `core_repo` and the listed `core_branch` of its base.
  `repo` is `core_repo.full_name`, `repo_id` its `github_id`, `head_ref` `head`, `base_ref` `base`, `version` the row's `read_at` (ADR-1137 keeps no version), `synced_at` `read_at`.
  `wg_id`: ADR-1137 keeps no workgroup; this side takes the workgroup of the pull request's newest task link (I-3), and a pull request without one has none (its setting is `404`, section 7).
  Fork, head owner and maintainer edits: not kept; every head counts as no fork.
- **I-2 mergeable**: ADR-1137 never stores `UNKNOWN`; it keeps the last answer with `mergeable_head_sha`, `mergeable_base_sha` and `mergeable_current` (false while a newer head or base waits for GitHub, also after a push to the base).
  This side reads `conflict` or `clean` only while `mergeable_current` is true and `mergeable_head_sha` is the current head, else `unknown`; `base_sha` is `mergeable_base_sha`.
  A commit of 64 characters (a SHA-256 repository) counts as `unknown`, because an order names commits of 40.
- **I-2 base tip**: the head of the listed `core_branch` of the base; for a base the hub lists no branch of (ADR-1137 lists only the branches of `core_repos.json`), the `mergeable_base_sha` while it is current.
- **I-7 live**: the repository is listed (`unlisted_at` null), readable (`read_error` null) and its reader is `ok`; `throttled` and `not_configured` are not live.
- **I-3 tasks**: ADR-1137's `core_pull_task` (task, role, source `operation` or `title`, time) replaces the link mapping `hub.pr_link_pull` for the decision.
  The responsible task (section 3) is computed over these rows.
- **I-4 signal**: ADR-1137 has no in-process signal; its change feed is `core_pull_change`.
  The sweep of section 11 reads it every 60 seconds (`detect._signalled`): a pull request with a change of the kinds `opened`, `merged`, `closed`, `reopened`, `head`, `mergeable` or `task` after its last decision is decided again, before the other candidates.
- **I-5 reads**: `pulls`, `conflicting` (open, `mergeable` `conflict`, `mergeable_current`), `changed`, `tasks_of`, `pull_of_link`, `installed` (`agent_hub.autofix.pulls.PullState`).

Missing in ADR-1137, kept inert here (acting on nothing, visible as such):

- **Link tag to pull request**: ADR-1137 keeps no `hub.pr_link` tag (its section 6 joins a pull request to tasks, not to links).
  `pull_of_link` answers nothing, so every link row carries `pull_id` null and `auto_fix` null, and a client offers the switch there not; the setting is reached through ADR-1137's pull request ID (its overview).
  ADR-608's `auto_fix.open` and the told-mark of a taken order go by task instead (`store.open_links`, `store.task_links`): an order of a task stands for the conflicts of the links that task watches.
  What would end it: `core_pull_task` (or `hub.pr_involvement`) keeping the involvement's link `(wg_id, epoch, tag)`.
- **App installations**: ADR-1137 keeps none (its reader is a different App); `installed` answers null for every owner, so `fork_unwritable` is never decided before an order and a fork is learnt from the session's refusal (section 8).
  What would end it: `head_owner_id` and `head_is_fork` on `core_pull`, and the `dfx-agent` App's installations (I-6).
- **Writer of the rows**: on this branch ADR-1137's reader writes no `core_pull`, `core_pull_change` or `core_pull_task` row yet (part 1 lists the repositories, part 2 is the App client); until it does, the adapter finds nothing and auto-fix orders nothing.

## Decision

### 1. Feature switch

- The feature is `auto_fix_conflicts` (`agent_hub.features.AUTO_FIX_CONFLICTS`); where it is on is a row of `src/agent_hub/features.json`.
- While it is off nothing of this decision exists: no route of it, no field in an assignment, a link read or the repository overview, no notification kind, no sealed event kind (`KIND_FEATURES`), and ADR-608's watch works exactly as it says.
- The agent tool and the web read the switch from `GET /v1/config` (`features.auto_fix_conflicts`) and hold none of their own.

### 2. Detection (point 1 of the order)

1. The source is the hub's central pull request state (interface above); no device reads GitHub for this decision, and no client's read decides (E-58).
2. A pull request is in scope while it is `open`, its repository is `live`, and a task is linked to it (I-3, I-8: ADR-1137's `core_pull_task`); a pull request no task is linked to is never ordered and never reported.
3. A conflict counts only on a consistent row (I-2) with `mergeable` `conflict`; `unknown` never counts and never clears.
4. Retrying an unknown state and reacting to a push are the central state's (I-2 rules 2 and 4); this decision neither reads again nor hints a device.
5. The decider runs in the sweep of section 11 on the change feed of I-4 (I-8: ADR-1137's `core_pull_change`) and over the consistent conflicts (`agent_hub.autofix.detect`).

### 3. The responsible task (point 2)

The hub decides it in `agent_hub.autofix.store.responsible`, over the pull request's task links of the central state (I-8: ADR-1137's `core_pull_task`), newest first:

1. The newest open task of a link of the task that created the pull request: role `created`, or a link by the title (ADR-1137 section 6, the title starts with the task's ID).
2. Else the newest open task of a link in a working role (`contexts.watch.WORKING_ROLES`: `created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `asked`); reading, commenting or reviewing makes no task responsible.
3. Else none: `no_task`, bound to the task of the newest link (section 8).

ADR-1137's own rule (the newest `created` row, else the newest row of any role) names a task also when it is closed or only read the pull request; this decision keeps its stricter rule, because it orders work.
There is no further fallback (decision 1 below).

### 4. The order (points 3 and 4)

A pull request has auto-fix **in effect** while the switch is on, its setting is `on` (section 7), and it is in scope (section 2).

On every decision (`agent_hub.autofix.store.decide(connection, pull)`, called by the signal's worker and the sweep, the pull request's advisory lock tried and its row in `hub.pr_fix_state` taken `FOR UPDATE SKIP LOCKED`, so a decider never waits and the holder decides):

1. A consistent `conflict` makes an order (`hub.pr_fix`, state `ordered`, a new UUIDv7 `id`) when all of these hold:
   - a responsible task exists (section 3);
   - the branch is not known to be unwritable (section 8);
   - no order of the pull request with the same `head_sha` and `base_sha` exists whose `cleared_at` is null (point 4: never twice for the same pull request, head and base, until the pull request was read clean in between), enforced by the unique index `pr_fix_once (pull_id, head_sha, base_sha) WHERE cleared_at IS NULL`;
   - no order of the pull request is open (`ordered`, `handed`) for the same `head_sha` - a newer base of the same head waits until that order ended (section 6), because `github.merge_base` merges the newest base tip anyway;
   - for the same `head_sha`, the newest order was taken, its turn ended (the session's state after `taken_at` was `idle` or ended), it was ordered at least `SAME_HEAD_S` (3600 s) ago, and the task waits for no person's answer (no open `human.question` or `human.approval` of the task), so a session that waits for a person on that head is not ordered again with every push to the base (decision 4).
2. An open order of the pull request that was not handed yet and whose head or base the state replaced is `superseded` by the new one, or `outdated` when there is no new one.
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
  - `failed`, `stopped`, `stopping`: nothing is handed; the device reports `lost`, and the hub wakes the task (section 6a).
- `POST /v1/device/fix-orders/{id}` takes the outcome `handed` (with `session_id`), `taken` (its platform prompt was accepted, `watch._accepted`), `lost` (the session ended before its agent took it) or `refused` (with the guest's code).
  The hub takes an outcome only for an open order: `lost` makes the order `ordered` again for the next session (section 6a), audited `lost`; `refused` ends it in state `lost`, audited `lost` with the guest's `code`.
- Before the hand-over the device asks nothing of GitHub; the hub outdates an order whose head or base moved (section 4 point 2) and the device's next fetch no longer lists it.

The device also writes the chat entry of point 8 (section 10) with the hand-over.
While an order of a pull request is open or taken and its turn not ended, the hub marks the pull request's links `auto_fix.open` in ADR-608's assignment, and the device hands neither the keeper's nor the watch's conflict notice for them (`watch.extra`): one prompt per conflict.
A taken order counts as told for ADR-608 (`told_session_id`), so `untold` and `blocked/conflict_untold` see it.

#### 6a. Wake (point 5)

A task whose newest main session ended while an order of it is `ordered` (never handed, or `lost`) is woken by the hub like a person's prompt would wake it (`agent_hub.autofix.wake`, from the outcome and from the job of section 11):

- the hub starts a new main session of the open task (`contexts.watch._start` with the reason `platform_conflict_fix`, one of `prompts.RETRY_REASONS`, so it takes over the prompts its predecessor did not deliver), also after a person's stop and after a failure HOT-51 would not retry, because a person's prompt starts one then too;
- at most once per pull request and `head_sha` (`hub.pr_fix.started_session_id`): a session the hub started for an order of the same head that ended without taking it is not followed by another start, so a failing task never loops; the order then is `blocked` with reason `wake_failed` and reported (section 8), and no new order is made for that head;
- a credit, budget or quota stop holds the new session as it holds a person's prompt;
- a closed task is never woken (ADR-608 section 4).

The new session's device gets the order on its next fetch and hands it as above, before the prompts the session took over.
A live session on a device that is away is not woken: the failover of ADR-087 moves it, and the order follows the newest main session.

### 7. Opt-out per pull request (point 7)

- The setting is a record of the platform per pull request, `hub.pr_fix_setting (pull_id, setting, set_by, set_at)`, with `setting` `on` or `off`; a pull request without a row is `on`.
- A person sets it with `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` `{setting}` (`auth=browser`, `wg:write` on the pull request's workgroup, I-1; `agent_hub.autofix.routes`), from the agent tool (`pr auto-fix <owner/name#n> on|off`) or the web.
  A session's request is refused (`forbidden`): a session neither switches it on nor off.
- `off` takes effect at once: no new order, an open order not handed yet becomes `outdated`, and a handed one runs to its end.
  ADR-608's telling applies to such a pull request as before.
- Every change is audited `pr.auto_fix_setting {pull_id, setting}`; the row is updated in place and never deleted (E-66).
- The owner's exclusions DFXswiss/agent#842 and DFXswiss/agent#947 are set `off` by a person with the agent tool once the feature is on in an environment; no list of pull requests is built into the code.

### 8. What cannot be done (point 6)

A `blocked` row carries `reason`:

- `fork_unwritable`: the hub knows it before ordering, when `head_is_fork` is true and `installed("dfx-agent", head_owner_id)` is false (I-6);
- `branch_protected`, `repo_not_allowed`, `identity`, `not_connected`, `merge_unsupported`: the session's own `github.merge_base` or `github.push` of the order's turn ended with that error code.
  The hub reads the code from the task's operation rows (type, state and error code are in the clear, 04-crypto.md section 7): the first such operation of the session between `taken_at` and the end of that turn.
  It needs no device and no GitHub read; no new order is made for that head, and a new head is ordered again;
- `no_task` (no open responsible task) and `wake_failed` (section 6a).

The hub tells a person once per pull request, `head_sha` and reason, never in a loop (`hub.pr_fix.notified_at`; a new head is a new occasion):

- the notification kind `pr.conflict_unfixable` (`agent_hub/autofix/notification_kinds.py`, feature `auto_fix_conflicts`, preference key `conflict_fixes`, `ref` `<reason>:<order ID>:<pull ID>`, `detail {order_id, pull_id, reason}`), written by `agent_hub.notifications.work.notify`;
  the central state's per-person notices (task `01a273cf`) show "could not be delivered" from this kind and do not add their own;
- an order that ends `lost` with a `refused` outcome is reported the same way with reason `undelivered`;
- to the responsible task's assignee, else its owner; for `no_task` to the assignee, else the owner, of the task of the newest link of the pull request;
- the step that unblocks it is the hub's, in the clear: for `fork_unwritable` the install link of the App on the fork's owner (`https://github.com/apps/<slug>/installations/new/permissions?target_id=<head_owner_id>`, the slug `agent_hub.autofix.pulls.APP_SLUG`, the one I-6 names), for the other reasons the refusal's code with the matching text of the client.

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
8. Never merge, close or force-push the pull request; if a resolution needs a decision of a person, ask with human.question and wait for the answer.
9. Then go back to the work you were doing before this instruction.
Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head {head_sha} (order {order_id}).
```

`{base_sha}` and `{head_sha}` are the first 12 characters of the commits; `INSTRUCTION_VERSION` becomes 2.

### 10. Visible (point 8)

- **Chat**: with the hand-over the device writes a sealed task event of the kind `pr.fix_instruction` through its outbox (`POST /v1/device/outbox`), sealed under the workgroup key like the session's other events: `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version: 2, priority: 1, session_id}`, taken from the order the hub handed.
  The kind is a row of `agent_hub.features.KIND_FEATURES` for `auto_fix_conflicts`.
  The web's chat and `agent-platform task follow` show it as one line: "agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for owner/name#n: head abc123, base develop at def456".
- **Audit** on the task, `pr.auto_fix {pull_id, event, order_id, reason, code}` with `event` `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost`, `blocked`, `started` or `notified` (`agent_hub.audit.actions`, `detail_schemas`).
- **Reads**: `agent_hub.autofix.store.states(connection, pull_ids) -> dict[UUID, AutoFix]` answers `auto_fix {setting, effective, state, reason, last_ordered_at, order, step}` per pull request.
  The repository overview of task `01a273cf` calls it for its pull requests.
  The link reads (`GET /v1/workgroups/{wg}/pr-links`, the single link read, the `link` of the involvement read) call it through `pull_of_link`.
  `effective` says whether it is in effect, `state` is `idle`, `ordered`, `handed`, `taken` or `blocked`, `reason` that of a blocked state, `last_ordered_at` when it last fired, `order {id, state, at}` the newest order and `step {reason, url}` the unblocking step of a blocked state.
- **Agent tool**: `pr show`, `pr list` and `repo overview` print `auto_fix` and `auto_fix_line` (`Auto-fix: on - last sent 2026-12-14 10:02 UTC`), `pr auto-fix <owner/name#n> on|off` sets it, and the guide's pull request section documents both.
- **Web**: the pull request row (`web/src/ui/pulls/PullRow.tsx`) and the repository page show the line and, for a person with `wg:write`, the switch (`web/src/ui/pulls/AutoFix.tsx`, `web/src/core/pulls/autoFix.ts`); a blocked state shows its step.

### 11. Hub job

`autofix.sweep` (every 60 seconds, `agent_hub/autofix/jobs.py`) decides every consistent conflicting pull request of `conflicting()` and every pull request with an open order (a lost signal, another hub process).
It also wakes the tasks of section 6a whose device does not report and reads the operation outcomes of section 8; a person is told in the transaction that blocks the order, so the job has no notification left to write.
It tries the audit lock first and ends the pass at once when another transaction holds it; it then tries each pull request's lock and takes its rows `FOR UPDATE SKIP LOCKED` (the task's prompt lock is tried too), so it never waits for a lock.
It takes at most `SWEEP_LIMIT` (200) pull requests per pass, the one decided longest ago first (`hub.pr_fix_state.decided_at`, which every decision moves): an order whose pull request is no longer in effect ends `outdated` (audited), one whose pull request the central state no longer knows too, so no row starves the others.

### 12. Data, contracts, metric

- Hub migration `20261214082911_pr_auto_fix`, series `hub` (no migration of the base yet, so it is reworked in place before its merge; it names pull requests of ADR-1137's `hub.core_pull` by ID without a foreign key and so requires none of its migrations):
  - `hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at)` (section 7);
  - `hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, priority, text, session_id, started_session_id, error_code, ordered_at, handed_at, taken_at, ended_at, cleared_at, notified_at)` with the unique index `pr_fix_once` (section 4);
  - `hub.pr_fix_state (pull_id, org_id, version, decided_at)`: the newest `version` of `hub.pull` decided, the lock row of section 4;
  - the kind `pr.conflict_unfixable` in `notification_kind_check`, built on the newest migration that changes that constraint (task `01a273cf`'s notices add kinds too: the second to merge requires the first).
  The first version's columns `pr_link_watch.pending_reads` and `recheck_at` and the table `pr_link_watch_hint` are not created.
- Runner migration (series `runner`, an ID): the cause `fix_order` and the columns `priority`, `handed_at` and `hold_until` of `runner.platform_prompt`.
- The hub deletes nothing of it (E-66): an order ends by its state, a setting changes in place.
- Contracts: `contracts/api/objects.json` (`fix_order`, `fix_order_outcome`, `auto_fix`, `notification_kind`), `enums/auto-fix-states.json`, `enums/auto-fix-reasons.json` and the change note `contracts/changes/PR-AUTO-FIX.md`.
- Specifications: 03-api.md section 6.1 (the device routes), 04-crypto.md section 7 (the order's text and keys in the clear, and I-3 if the owner decides D-1 so), 05-runner.md section 11.5.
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
- ADR-608's assignment item of `GET /v1/device/pr-watch` carries `auto_fix {open}` and nothing else.
- Reads and the frame `pr_watch`: `auto_fix {setting, effective, state, reason, last_ordered_at, order, step}`; `order` is `{id, state, at}` or null, `step` is `{reason, url}` or null, `url` `https://…` (the install link of the App) or null.
- Every link row (the list, the single link read and the `link` of the involvement reads) carries `pull_id` beside `auto_fix`: the UUIDv7 of the pull request of the central state the link maps to (`pull_of_link`, I-3), null while it maps to none or nothing is bound, and then `auto_fix` is null too.
  Clients offer the auto-fix switch only for a link with a `pull_id`; `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` answers that pull request's `auto_fix`, which the clients put on every link of that `pull_id`.
- The notification `pr.conflict_unfixable` names the task (`task_id`); its step is read on the task's pull requests.
- `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` takes `{setting}` and answers the pull request's `auto_fix`.
- The order states are `ordered`, `handed`, `taken`, `outdated`, `superseded`, `lost` and `blocked` (`enums/auto-fix-states.json`); the reasons are those of section 8 (`enums/auto-fix-reasons.json`).

## Decisions on the open points (2026-12-14)

The main session of the task decided the points the draft left open; the sections above follow them.

1. **Responsible task**: the rule of section 3 - the link's own task if open, else the task of the newest involvement row in a working role if that task is open, else no task (`no_task`, section 8).
   There is no further fallback.
2. **A closed task's link without an open responsible task**: the central state reads it anyway, so the first version's read-only assignment to the closed task's device is not needed; a consistent conflict there produces the one `no_task` report.
3. **Report recipient**: the task's assignee, else its owner; for `no_task` the assignee, else the owner, of the task of the pull request's newest link.
4. **Same head, new base**: a new order only after the previous order was taken and its turn ended, never while the task waits for a person's answer (an open `human.question` or `human.approval`), and at most once per hour per pull request and head.
5. **Wake**: start the session like a person's prompt, also after a person's stop or a failure HOT-51 would not retry, at most one start per pull request and head; then `blocked` with reason `wake_failed`, reported once.
6. **A stalled session** is a device that is away: the failover of ADR-087 handles it, and there is no extra mechanism.
7. **The instruction text v2** replaces v1 for every sender (a person's "Fix conflicts", `pr fix-conflicts`, the hub's order); the hub's order adds the reason line (pull request, head, base).
8. **GitHub's answer decides**: a consistent `conflict` of the central state counts without a merge of a device (the first version's confirmation, c92f3ca0, needs a device that reads GitHub); a wrong conflict costs one turn that ends with `up_to_date` (instruction step 2).

## Open for the owner

- **D-1 (mapping in the clear)**: the hub keeps `hub.pr_link_pull`, the relation of a task's link to a pull request of a core repository in the clear (I-3).
  Recommended: yes, for core repositories only, written by the devices that hold the workgroup key; without it the hub cannot name a pull request's task, and neither this decision nor the central state's "responsible task" works.
- **D-2 (text in the clear)**: the hub builds and stores the instruction text with repository, number and commits in the clear (section 5).
  Recommended: yes; it holds the same facts in the clear under the decision of 2026-12-14, and the chat event stays sealed.
- **D-3 (the App's installations at the hub)**: the hub learns where `dfx-agent` is installed, from the App's deliveries sent to the hub or from a list read with the App's key (I-6).
  Recommended: the App's `installation` deliveries to the hub, no key; until then a fork is learned from the session's refusal.
- **D-4 (ADR-608's device watch)**: it still reads GitHub on the devices to tell conflicts; recommended that task `01a273cf` moves it onto the central state after this lands, and the device watch then ends.

## How it lands

ADR-1137's central state is merged into `develop`, so pull request #1088 carries the whole decision, its wiring (Part E) included, behind `auto_fix_conflicts`:

1. The guest's `first`, the deliverer's lock and `runner.platform_prompt.priority`, the instruction v2 (section 9), the device routes and the delivery of section 6, the setting, wake and report machinery with their tables, the notification kind, the chat event, the agent tool and the web.
2. The decider (`agent_hub.autofix.detect`) and the reads read the central state only through the port `agent_hub.autofix.pulls`; the hub binds ADR-1137's tables (`core_state.CoreState`, I-8) at its start, and the unit suites bind the double `tests/platform/hub/autofix/pulls_double.py`.
3. What ADR-1137 does not keep stays inert (I-8); until its reader writes rows, auto-fix finds nothing and orders nothing, and ADR-608 works as before.
4. The migration needs no `-- requires:` of ADR-1137's: `hub.pr_fix` names a pull request by its ID without a foreign key, like every other table that names an ID of another area.

## Work breakdown

Parts with disjoint files; the interfaces are the interface section and sections 4 to 13.
Each part adds its tests in the same change; the integration tests run against a real PostgreSQL and mock GitHub, the guest and the hub as CONTRIBUTING.md requires.
Each part names, in its pull request, the mutations below and the test that fails under each (mutation evidence).

### Part A: hub decider (detection from the central state)

- Files: `src/agent_hub/autofix/pulls.py` (new, the port of I-5), `src/agent_hub/autofix/detect.py` (new), `src/agent_hub/autofix/store.py` (orders, `decide`, `responsible`, `states`), the hub migration, `tests/platform/hub/autofix/pulls_double.py` (new, the double of I-5).
- The hub's copy of the text v2 (section 9): `src/agent_hub/autofix/instruction.py` (new) and its twin test `tests/platform/test_fix_instruction_twins.py` (new).
- Removes from the first version: `contexts/watch.py`'s call of `decide`, `again_s` and `pending_reads`, the `recheck` route and `pr.recheck`, the hint `pr_watch_now` in `webhooks/routes.py` with `pr_link_watch_hint`, the read-only assignment (`READ_ONLY_SQL`), `conflict_key`, `head_key`, `sealed_step`, `Facts` and `models.FactsModel`, `RecheckRequest`.
- Tests:
  - detection: a consistent conflict orders; `unknown` never orders and never clears; a conflict whose `base_sha` is not the branch tip, or whose repository is not `live`, does nothing;
  - no repeats: the same pull request, head and base twice gives one order; again after a clean read; a new base on the same head while handed waits, after the turn within and after `SAME_HEAD_S`; a new head orders; two concurrent decisions make one order;
  - the responsible task: link task open, closed with an open last worker, none gives `no_task`; a pull request with no link is never ordered and never reported;
  - the switch off does nothing.
- Mutations: count `unknown` as a conflict; drop `base_sha` from the key; drop the branch-tip check; drop the `live` check; drop the "no link" filter.

### Part B: device (delivery only)

- Files: `src/agent_runner/github/autofix.py` (reduced to `deliver`, `outcome`, `chat`, `prompt_id`), `src/agent_runner/github/fix_instruction.py` (v2, stays in place: section 9), `src/agent_runner/github/watch.py` (only `auto_fix.open`), `src/agent_runner/prompts/deliver.py`, `src/agent_guest/delivery.py`, the runner migration.
- Removes from the first version: `facts`, `unwritable`, `step_of`, `keys_of`, `Keys`, `Plan`, `plan_of`, `carry_out`'s re-read of the conflict key, `crypto.prnotice.fix_head_key` and the step seal, the 04-crypto labels `pr-fix-head` and `pr-fix-step`, the cause `conflict_fix` of `credentials.acting` (no device acts for an owner to read).
- Tests:
  - priority 1 ahead of a person's waiting prompt in an idle and in a working session, behind the prompt being typed;
  - `lost` when the session ends before taking it; `refused` with the guest's code; the chat event and its seal;
  - no keeper or watch notice while `auto_fix.open`; an older guest without `first` fails visibly;
  - a GitHub double that fails on any call shows the delivery reads nothing of GitHub.
- Mutations: drop `first: true`; let a person's prompt register while a priority-1 prompt is handed; drop the `auto_fix.open` suppression.

### Part C: hub delivery, wake and report

- Files: `src/agent_hub/autofix/delivery.py` (new: the device routes, the hint `fix_order_now` and its contract `contracts/ws/device/fix_order_now.json`), `src/agent_hub/autofix/wake.py` (new), `src/agent_hub/autofix/setting.py` (new), `src/agent_hub/autofix/blocked.py` (new: the fork check of I-6, the operation outcome of section 8, the step).
- Files it changes besides: `src/agent_hub/autofix/notification_kinds.py`, `src/agent_hub/autofix/jobs.py`, `src/agent_hub/sessions/prompts.py` (the reason), `src/agent_hub/audit/actions.py` and `detail_schemas.py`, `contracts/`, `docs/platform/spec/03-api.md`.
- Tests:
  - delivery: the device gets only its sessions' orders; outcomes move the states; `lost` re-orders for the next session; the sweep orders after a lost signal;
  - wake: it starts once per head after a failure and after a person's stop, a second start is refused and `wake_failed` is reported once;
  - unwritable fork: a fork without the App is `fork_unwritable` before any order, with the install link, once per head and again for a new head;
  - refusals: `installed` null orders and a refused `github.merge_base` of the turn blocks with its code; `undelivered` is reported once.
- Mutations: drop the once-per-head bound of the wake; drop `notified_at`; read the operation outcome outside the order's turn.

### Part D: opt-out, agent tool and web

- Files of the hub and the agent tool: `src/agent_hub/autofix/routes.py` (the setting by pull request), `src/agent_platform/pulls.py`, `src/agent_platform/autofix.py`, the renderer of `task follow` for `pr.fix_instruction`, `src/agent_platform/guide.md`, `docs/platform/spec/11-agent-access.md`.
- Files of the web: `web/src/core/pulls/instruction.ts`, `web/src/core/pulls/autoFix.ts`, `web/src/ui/pulls/AutoFix.tsx`, `web/src/ui/pulls/PullRow.tsx`, the chat renderer of `pr.fix_instruction`, the strings of both languages.
- Removes from the first version: the client's recheck call after a fresh read, the opening of a sealed step.
- Tests:
  - opt-out: `off` outdates an open order not handed yet and a handed one runs to its end; a session's request is refused; the audit; a reader sees no switch;
  - agent tool: the command against a hub double for on, off, a refusal and an older hub (`404`); the line in `pr show` and `pr list`;
  - web: the line, a blocked state with its step; no client decides a state (`web/tests/core/database-truth.test.ts`);
  - the v2 text with and without the reason line, and the twin test.
- Mutations: ignore the setting in `decide`; accept a session's request.

### Part E: wiring (in #1088, since ADR-1137 is merged)

- Files: `src/agent_hub/autofix/core_state.py` (new: the adapter of I-8), `src/agent_hub/autofix/pulls.py` (the default binding, `PullTask`, `tasks_of`, `changed`), `src/agent_hub/autofix/detect.py` (the change feed, `_signalled`), `src/agent_hub/autofix/store.py` (the responsible task over task links, `task_links`, `open_links` by task), `src/agent_hub/autofix/delivery.py` and `setting.py`.
- The repository overview of task `01a273cf` calls `store.states` for its pull requests once it has a route of its own; that call is that task's (it adds nothing to this side).
- Tests: `tests/platform/hub/autofix/test_core_state.py` against real rows of ADR-1137's tables: a write of the central state with its change row leads to exactly one order handed to the session's device, a push to the base changes nothing until the re-read, and that re-read outdates the order; every mapping rule of I-8.

Parts A to D ran in parallel on the branch of #1088; Part E followed the merge of ADR-1137.

## Consequences

- A conflicting head of a task's pull request is fixed before the session's other work, and the reviews run again on the merge commit as the repository's rules require.
- One more prompt type jumps the queue of a person's prompts; it is the only one, and a person switches it off per pull request.
- No device reads GitHub for this decision; its cost at GitHub is the central state's.
- Detection is as fresh as the central state: a webhook and one re-read of GitHub's mergeable after a push.
- The hub holds the order's text and the relation of tasks to pull requests of core repositories in the clear (D-1, D-2).

## Alternatives

- **The device watch of ADR-608 as the source** (the first version): it reads GitHub on the devices, which the owner's decision of 2026-12-14 ends for the pull request state; replaced.
- **The device builds the text**: it needs no fact the hub lacks any more, and keeping it there keeps a device in the decision; rejected.
- **Keep the notice and only reword it:** a notice still yields to a person's prompt and waits for the turn's end; the owner asked for priority 1; rejected.
- **Wake only where HOT-51 would:** the owner asked that the instruction starts the session like a person's prompt; the start is bounded per head instead.
- **A device confirms GitHub's conflict by its own merge**: it brings back a device that reads GitHub; a wrong conflict costs one short turn instead (decision 8).
- **No mapping, match by the pull request's author or title prefix**: not every task's pull request carries the session prefix, a person's link has none, and a title can be changed; rejected.
