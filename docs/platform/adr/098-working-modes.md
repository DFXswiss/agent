# ADR-098: Working modes – what runs locally today becomes a selectable mode of a task, never mandatory and never on by default; the local tool and the legacy hub retire

Status: Accepted (2026-11-26, KOR-72; design only, built by the packages named in §9; the draft was reviewed by two
reviewers with fresh context – conformity with the concept, completeness of the inventory – and their findings are
worked in); §5 `notifications` and the alternative "Replies by mail or Telegram as instructions" amended by ADR-706
for the hosted orchestrator's linked Telegram accounts, pending the owner's E-57 decision; amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72)): a turn of text typed into the session's window has no verified instruction to quote, so it
never switches a mode on (`runner.session.turn_typed`, stamped on the operation as `actor_typed`); and in sections 3
("The chooser's rights count") and 4 a driver's operations act with the task's access (the task owner's records, the workgroup's settings), not with the
chooser's rights - the chooser is their acting user for the audit only.
Amended by [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17, the owner's decision): section 3's rule that a session's agent switches a mode on only with a quoted instruction does not hold for the user's hosted orchestrator, which switches a mode on for its user (way `tool`, chosen by the user); every other session's agent keeps it.
The switch-off when the chooser loses
`wg:write` (`chooser_left`, and the hold until it reaches the device) stays: it ends a mode whose chooser may no
longer write there, it grants nothing.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the mode `subscription_login` logs in and renews subscriptions in the central executor, never on a runner device of the platform (§2, P2);
in §4 and §7 a driver in the runner uses no credential and reads no external state with one - it requests operations, which the central executor runs with the credential (§4, P4) -, and an access of §7 is a record sealed to the central executor, never a sealed credential on the platform devices that serve the mode;
in §3 the check of the quote of `task.mode` against the person's prompt moves, with the last steps of P7, from the device to the party open decision D-538-3 names for verifying a prompt (§4a); devices of an organization keep this decision until D-538-1 (§6).
Amended in part by [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) (2026-12-10, rule [E-74](../KONZEPT.md#e-74), decision 8): §5 - messages the owner's sessions send as the owner from the owner's own mailboxes and accounts (`mail.send`, `telegram.send`) carry content.
Amended in part by [ADR-840](840-coordinator-mode-first-slice.md) (proposed 2026-12-09): §5 - the row `coordinator` resolves a conflict on a head in a fork by the rebase of the task's own fork branch while the merge commit is refused for it; §9 - the first slice of step 4 needs step 1 only.
Amended in part by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (2026-12-16, superseding ADR-840): §5 - the mode `coordinator` has no driver; the hub runs the pull-request process of its task as a state machine (rule E-88) and gives the session bounded jobs, one per pull request at a time ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)).
Amended in part by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (2026-12-24, addendum "The hub leads every pull request"): §§2-3 - while the switch `hub_leads_pulls` is on, the hub switches the mode `coordinator` on by itself for the responsible task of an open pull request in a core repository (way `hub`).
A person switches it off as every mode, and it then stays off.
Amended in part by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (2026-12-27, addendum "A session leaves the mode on"): §3 "Revocable" - a session no longer switches `coordinator` off while its task has an open pull request; a person still does.
Amended in part by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (2026-12-28, addendum "Whether the hub leads is a setting of the workgroup"): §§2-3 - the hub switches the mode on by itself only for the tasks of a workgroup whose setting `hub_leads` an admin of the organization switched on (off without a row); the switch `hub_leads_pulls` is gone.
Amended in part by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (2026-12-31, addendum "The way back"): §3 - when that setting goes off, the hub switches the modes it switched on itself off again (`hub_leads_off`).

- [KONZEPT](../KONZEPT.md): [E-32](../KONZEPT.md#e-32), [§10](../KONZEPT.md#k-10), [Idee 34](../KONZEPT.md#k-idee-34)
- Deviates from DESIGN.md: no
- Summary: Working modes: everything that runs locally today becomes a selectable mode of a task (catalogue `a38`, `orchestrator`, `coordinator`, `merge_lane`, `mac_checks`, `release_ops`, `notifications`, `prod_error_fix`, `subscription_login`), never mandatory and never on by default;
  chosen in the web, with the agent tool or by a sentence of the instruction (`task.mode` with a quote the runner checks against the verified prompt), recorded, visible and revocable; deterministic work by runner drivers, the session only asks; A38 through the guard's comment formats; accesses (Apple, production, mailboxes, Telegram, subscriptions, GitHub accounts, test Macs) as owner decisions;
  retirement of the legacy tool and hub.
  The one preselection, `coordinator` where the organization's setting `default_modes` names it, is the creating person's choice (ADR-1417 addenda "The chosen default" and "The default is a setting").
  Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").

Implements [E-32](../KONZEPT.md#e-32) (nothing runs locally; every local building block becomes a selectable way of
working of the platform, never forced and never active by default; a session started with "halte dich an A38" or
"baue Feature xy, nutze den Orchestrator" carries it out completely), with the interpretation
[A19](../KONZEPT.md#a-19) (what only stores, shows or wakes up goes into the platform's basic functions and is not a
mode).
Since the owner's order of 2026-12-21 the one exception to "never active by default" is the preselected `coordinator` where the organization's setting `default_modes` names it, the creating person's choice ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").
Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
Under the rules [E-04](../KONZEPT.md#e-04) and [E-27](../KONZEPT.md#e-27) (an agent can do everything a person
can), [E-05](../KONZEPT.md#e-05) (a missing prerequisite is initiated), [E-11](../KONZEPT.md#e-11) (no restriction
nobody asked for), [E-25](../KONZEPT.md#e-25) (no protection layers beyond what is needed),
[E-26](../KONZEPT.md#e-26) (simple for agents) and [E-31](../KONZEPT.md#e-31) (subscriptions only where their owner
switches them on), the concept's [§5](../KONZEPT.md#k-5) (the hub sees no content), [§10](../KONZEPT.md#k-10) (the
session executes nothing itself; every action is a controlled platform operation, checked
[formally, not by content](../KONZEPT.md#k-10-b7)), [§12 Punkt 5](../KONZEPT.md#k-12-b5) (content-free pings),
[Idee 34](../KONZEPT.md#k-idee-34) (one delegated main orchestrator per user), [Idee 42](../KONZEPT.md#k-idee-42)
(roles keep work, review and release apart) and [Idee 43](../KONZEPT.md#k-idee-43) (one main agent per task, fresh
context), and the interpretations [A2](../KONZEPT.md#a-2) (branches are updated by merge commit, a rebase only after
an explicit decision), [A3](../KONZEPT.md#a-3) (the execution ban concerns platform sessions, not the user's
computer) and [A15](../KONZEPT.md#a-15) (every instruction belongs to the verified person who gave it).

Amends [ADR-020](020-notifications-in-app-and-session-pings.md) (a content-free outside channel, §5),
[ADR-021](021-single-agent-software-v1.md) only by naming the open point of §5 (no second agent software is
decided here) and [CUTOVER.md](../CUTOVER.md) §7 (preconditions for retiring the legacy hub, §6).

## Amendment 2026-12-04 (rule E-58)

Which modes a mode needs, transitively, is computed once, by the hub
(rule E-58 of the concept, `KONZEPT.md#e-58`: a business figure, state or rule is computed by the hub and served on a
route).
`GET /v1/modes` lists each entry with `needs_all` (every mode it needs, directly or through another, in
dependency order: each mode after the modes it needs); the web shows the modes of `needs_all` that are not chosen and offers them in one step
(§2), switching them on in that order and then the entry, and `agent-platform modes list`
prints the same list.
Neither computes it any more.
The rule of §2 (a mode whose direct needs are off is refused with
`mode_needs`) is unchanged.

## Context
- **What runs locally today** (inventory with evidence, gaps and effort per building block and per command: the
  package report of KOR-72, kept outside the repository because it names devices).
  Three groups:
  1. The legacy tool `agent` (`src/agent_cli`, about 77 000 lines): a ledger of sessions, tasks, rounds and checks in a
     loopback PostgreSQL synchronised with the legacy hub; a device daemon (LaunchAgent) with the knock loop and one
     coordinator loop per configured worker; the issue coordinator with lanes, orders, preconditions and conflict
     mandates; A38 (test report, review records, the PR guard, local CI comments, workflow and environment
     approvals); AI accounts (pools, logins, model slots, token keep-alive, usage readers); error-fix, mail and
     Telegram acts; a loopback dashboard; skills that tell a session how to use all of it.
  2. The legacy hub `agent-core` (`src/agent_core`): teams, the team record, passkeys, device keys.
  3. The tooling with which the platform itself is built, checked, merged and released (E-32 names it): starting
     work packages as sessions on several subscriptions, gates and end-to-end runs on test devices, a merge lane,
     release and operations steps including the signed runner package of ADR-074.
- **What the platform already has** and the modes build on: tasks with one main agent and full subagents
  ([ADR-088](088-full-subagents-and-limits-as-settings.md)); rights profiles, `review.verdict`, `github.merge` and merge
  criteria ([ADR-094](094-rights-profiles-and-agent-roles.md)); test runs in fresh VMs
  ([ADR-080](080-test-runs-as-operations.md)); the work VM ([ADR-059](059-work-vm-on-request.md)); the browser
  ([ADR-085](085-browser-as-platform-operation.md)); the pull-request index and "Fix conflicts"
  ([ADR-084](084-fix-conflicts-by-merge-commit.md)); GitHub identities ([ADR-078](078-github-identities.md)); central
  subscriptions with use per subscription and the sign-in link read from a mailbox on the device
  ([ADR-011](011-claude-subscription-login.md), [ADR-090](090-every-subscription-logged-in-centrally.md),
  [ADR-092](092-full-subscription-login-and-renewal-on-the-device.md)) and model access with fallback
  ([ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md)); the main orchestrator on platform hardware
  ([ADR-082](082-agent-own-identity.md) §6); the own-device runner package ([ADR-074](074-own-device-without-terminal.md));
  the situation view ([ADR-076](076-situation-view-and-attention-categories.md)); in-app notifications
  ([ADR-020](020-notifications-in-app-and-session-pings.md)); and a precedent for a brief that a task carries
  (the process analysis, [ADR-097](097-process-analysis.md) §1).
- **What is missing in general** (beyond each building block's own gap): a way to choose a way of working per task,
  platform components that do deterministic multi-step work over time (watching pull requests, trains, release
  steps) instead of a model polling, operations for a few GitHub steps (leave draft, back to draft, line comments)
  and the accesses that some ways of working need (Apple signing, production, mailboxes, Telegram).
- The legacy design already separates the two roles this ADR keeps: scripts own monitoring, lanes, tests and every
  GitHub step; models do the work they are asked for and never poll (DESIGN.md §§19.1, 19.7).

## Decision

### 1. A working mode is a named building block of a task
- A **mode** is a catalogue entry `{name, version, title (de, en), brief, operations, drivers, settings, needs,
  accesses}`:
  - `brief` – a section of the harness rules (`images/harness/RULES.md`, one section per mode, shipped with the golden
    like the process analysis brief) that tells the session what the mode expects of it;
  - `operations` – the operation types the mode uses, new ones included (§8);
  - `drivers` – platform components that do the deterministic part (§4);
  - `settings` – a JSON schema of what a person may set for the mode (e.g. the target repositories of A38); stored per
    task, kept per workgroup as a template (§2);
  - `needs` – other modes it requires (§2: never switched on implicitly) and prerequisites of the register
    [spec/15-prerequisites.md](../spec/15-prerequisites.md);
  - `accesses` – the credentials of §7 the mode can use, each optional.
- The catalogue is a contract (`contracts/modes/INDEX.json`, one file per mode), versioned with the hub, readable by
  every member (`GET /v1/modes`) and by agents (`agent-platform modes list`, one line per mode, E-26).
- **Catalogue v1** (names are stable identifiers; the web shows the titles):

  - Mode: `a38`
    - Title: A38
    - Replaces locally: the author's side of A38: `agent a38 run`, the report and review comments, review rounds of model slots `first`/`second` (the guard stays, §6)
  - Mode: `orchestrator`
    - Title: Orchestrator
    - Replaces locally: starting and following work packages: plan, packages, helpers on own subscriptions, review, release proposal
  - Mode: `coordinator`
    - Title: Issue coordinator
    - Replaces locally: `agent coordinate`, orders, preconditions, conflict mandates, GitHub mention intake
  - Mode: `merge_lane`
    - Title: Merge lane
    - Replaces locally: precheck, train, register renumbering, one gate run per train
  - Mode: `mac_checks`
    - Title: Checks on Mac hardware
    - Replaces locally: gates and end-to-end runs on test devices
  - Mode: `release_ops`
    - Title: Releases and operations
    - Replaces locally: release and deploy steps, operations checks, runner package signing
  - Mode: `notifications`
    - Title: Notifications
    - Replaces locally: mail and Telegram acts (content-free messages, §5)
  - Mode: `prod_error_fix`
    - Title: Error fix from production
    - Replaces locally: `agent watch errors` and the error-fix skill
  - Mode: `subscription_login`
    - Title: Subscription login
    - Replaces locally: browser login of subscriptions, keep-alive, usage readers of further vendors

- Modes **add** behaviour to a task; they never narrow what the task's own sessions may do (that is a rights profile,
  ADR-094) and never widen what the person who chose them may do ([E-04](../KONZEPT.md#e-04), A3).
  A mode that
  starts children may give them a built-in role (A38 review children get the role `review`); ADR-094 applies
  unchanged (a child is never wider than its parent).
- **Basic functions are not modes** ([A19](../KONZEPT.md#a-19)): the ledger, the knock wake-up, the dashboard, the
  session store and the legacy hub only store, show or wake up; their platform counterparts (tasks, sessions,
  operations, pings, the web client, the situation view) exist without any choice and change no way of working.
  The
  legacy spine, checklists and done gates are not rebuilt; their effect is carried by operations, `review.verdict`,
  merge criteria and the drivers of the modes.

### 2. No mode without a choice
- **Nothing switches a mode on by itself**: no default at installation, for an organization, a workgroup, a task
  kind, a role, a profile, a template, a repository or a catalogue update; no "last choice remembered"; no mode on a
  subagent that its task does not have.
  A workgroup may keep **settings** of a mode (A38 target repositories, the
  merge-lane recipe); they act only on tasks that chose the mode.
  The web may show the modes a workgroup used before
  as suggestions; a suggestion is never a choice.
  The one preselection is `coordinator` while the organization's setting `default_modes` names it (section 3, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").
  It is ticked in the creating person's own form or named by the person's own `task create`, which the person sees and may decline, so the hub still switches on only what that person sends.
  Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
- A mode that `needs` another is refused while the other is off (`mode_needs`).
  Nothing is switched on implicitly,
  but the missing step is initiated ([E-05](../KONZEPT.md#e-05)): the web and the tool offer to choose both in one
  step, and on the sentence path the platform asks the instructing person with a `human.question` whose answer
  "both" is that person's choice.
- **Without a mode a task works exactly as it does today.**
  No existing behaviour moves behind a mode.
- A test (E-19) asserts that `hub.task_mode` rows are written only by the ways of §3 and that no installation,
  migration or creation path writes one.

### 3. Ways to choose, one record, always revocable
- **Web**: the task form has a field "Arbeitsweisen" (empty); the task page shows the active modes as chips with
  settings and "Ausschalten".
  This is a person's choice in a browser session.
  One exception, the owner's order of 2026-12-21 ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addenda "The chosen default" and "The default is a setting"): while the organization's setting `default_modes` names it (empty by default since 2026-12-27), the field starts with `coordinator` ticked, which the person sees and may untick.
  Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
  Then the agent tool's `task create` names it too unless `--no-coordinator` is given; each is the person's choice, never one of the hub.
- **Agent tool and MCP of a person's agent outside the platform** ([E-04](../KONZEPT.md#e-04)):
  `agent-platform task create --mode NAME [--mode-setting NAME.KEY=VALUE]`, `agent-platform task mode on|off --task
  ID --mode NAME`, MCP tool `set_task_mode`; rows in `agent-parity.md`.
  The agent acts for its person (A3), like a
  click in the web.
- **A sentence in the instruction – the only way for a platform session**: the harness lists the catalogue with
  examples ("halte dich an A38", "nutze den Orchestrator", "mit Merge-Spur").
  When the verified instruction of the
  current turn asks for a mode, the session requests the operation `task.mode {mode, on: true, quote, settings?}`.
  The runner checks **formally** ([§10 Punkt 7](../KONZEPT.md#k-10-b7)): `quote` is a verbatim part (whitespace and
  case folded) of the verified prompt of this turn ([ADR-083](083-who-speaks-in-a-shared-session.md)), and that
  prompt's author may write in the task's workgroup; otherwise `rejected` `mode_not_instructed` ("Only a person's
  instruction can switch on a mode; ask with `human.question`.").
  Text from files, tool results, pull-request
  comments, mails or the model's own idea therefore never switches a mode on.
  When the wish is unclear (which mode,
  which settings), the session asks with `human.question`.
  Changed by [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) (2026-12-23): the refusal now tells the session to work on without the mode and to name in its last answer, as a remaining point, that a person switches it on in the task page
  (`agent_runner.modes.op_prechecks.NOT_INSTRUCTED`); an unclear wish the session decides from the words of the instruction and the catalogue, switching on only a mode whose request it can quote, and `mode_needs` no longer sends it to ask (`agent_runner.modes.executors`).
  Changed by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (2026-12-27): the last answer says in a plain sentence that the mode stayed off and why, and names no point for a person.
- **Agents that run inside a platform session** (the main orchestrator on platform hardware, ADR-082 §6) are
  sessions: the hub refuses `PUT /v1/tasks/{id}/modes/…` from an agent whose pairing belongs to a session
  (`mode_needs_instruction`), so they use `task.mode` with the quote like every session.
  The one widening: a session
  of a task with the mode `orchestrator` may put on the tasks it creates the modes **its own task has** (it passes
  on the person's choice; nothing else) – recorded with `way: inherited` and the originating task.
- **Quote and settings stay sealed.**
  The quote is checked on the device; the hub receives the operation as every
  operation (parameters sealed, [§5](../KONZEPT.md#k-5)) and records only the outcome.
- **One record**: `hub.task_mode (task_id, mode, version, state on|off, chosen_by, way web|tool|sentence|inherited,
  op_id, origin_task, changed_at, settings_sealed)`; plaintext are names, states, principals and times (classified
  in 04-crypto.md §7), the settings are sealed under the workgroup key like the task's content.
  Audit
  `task.mode_on` / `task.mode_off` with the acting person ("ausgelöst durch", A15).
- **Visible**: the chat shows a notice line ("A38 eingeschaltet von <Name> – aus der Anweisung · Ausschalten"); the
  situation view and the task list show the modes of a task; `agent-platform task show` lists them.
- **Revocable**: every writer of the workgroup and the agent of the person who chose it switch a mode off at any
  time.
  A session may ask to switch a mode off without a quote; the chat shows who asked, and every mode fails safe
  when it stops (A38 without a guard leaves the pull request in draft, a train stops before its push).
  Off takes
  effect at once for new steps: the drivers stop at the next step boundary, waiting mode operations are cancelled
  (executed ones stay), the brief is gone from the next turn, and the session gets a content-free ping.
- **The chooser's rights count.**
  Drivers act with the rights of the person who chose the mode (A15).
  If that
  person loses write access to the workgroup or leaves the organization, the mode is switched off (`chooser_left`)
  and the chat says who can switch it on again.
  Until that switch-off reaches the device, its driver holds the mode as
  soon as the device's verified log shows the loss: no step, no operation, no wake (`credentials.acting.still_acting`).
- A mode stays on for the task – across follow-up prompts, resume ([Idee 40](../KONZEPT.md#k-idee-40)) and device
  moves – until it is switched off or the task is closed.

### 4. The session asks, platform components run
- The session executes nothing itself ([§10 Punkt 3](../KONZEPT.md#k-10-b3)); it requests operations as today.
- **Drivers** are the deterministic parts of a mode: platform code in the runner of the device that serves the task
  (the legacy design's "scripts").
  A driver watches external state (pull requests, checks, a mailbox, error logs),
  advances step machines (gates, trains, review rounds, releases) and requests the same operations a session would,
  under the task's GitHub identities and the rights of the person who chose the mode, while that person still holds
  them (section 3, "The chooser's rights count").
  Every driver step is an
  operation record with audit ([§11](../KONZEPT.md#k-11)), and a driver never runs a model in place of the session:
  when there is work for the model (a review finding, a red gate, a new error) it gives the session a ping and a
  sealed event, resuming a paused session first ([ADR-072](072-session-context-resume.md)).
  **Models never poll and
  never wait.**
- **Drivers run no repository code on the device.**
  Everything that executes code of a repository (tests, the A38
  jobs, a renumbering recipe, a release build) runs as `test.run` in a fresh VM (ADR-080) or a VM of its kind;
  the driver only reads the result.
  Credentials are used by the driver outside the VM (signing an artefact the VM
  built, pushing a ref), never handed into it ([E-08](../KONZEPT.md#e-08)).
- External state is **read by the runner** (as `github.pull_status` in ADR-084), not pushed to the hub: GitHub
  webhooks to the hub would hand the hub plaintext content.
  Polling intervals are mode settings with a generous
  default and share one rate budget per GitHub identity.
- A mode that watches beyond one turn (A38, coordinator, notifications, error fix) keeps its task **open** while it is
  on; the task's attention record (ADR-076) shows "watching" with the next step.
  A paused session costs nothing; driver
  time is runner time, not VM time ([ADR-062](062-prepaid-credit-and-usage-billing.md) unchanged; a resumed session
  and every test VM are billed as usual).
- Drivers keep their state in the runner database and report it to the hub as metadata (state names, counters,
  times) plus sealed events.
  They survive restarts and device moves ([ADR-087](087-device-failure.md)): the new
  device takes over the driver state from the sealed events.

### 5. What "completely" means
A mode is complete when the platform does, without anything local, what the local building block does today.
The
acceptance of each build package checks this list against the legacy behaviour; a known difference is named here and
stays open in [KONZEPT part D](../KONZEPT.md#d-offen) until closed.

- Mode: `a38`
  - Complete means: Draft right after the first signed commit; the repository's A38 policy (`.github/a38.json`) run job by job with `test.run` (commands, compose, HTTP smoke and immutable adapters) and the report posted as the local-CI comment (`docs/a38.md`, `docs/local-ci-v1.md`) for the current head;
    the review runs A (quality and logic, model slot `first`) and B (slot `second`), each a child with the role `review` on the provider pinned for its slot, findings as pull-request line comments and the records as `A38-REVIEW:v1` comments, a new head starts a new run; zero findings on the current head, or on an earlier reviewed commit from which the current head differs only in `.md` files;
    CI green on this head; leave draft where the repository has no guard.
    The second review may come from configured team members instead of slot `second` (asked with `human.question`, answered on the platform).
    **The mode never merges**: it never requests `github.merge`, and since the owner decision of 2026-12-14 the hub merges every finished pull request by default (ADR-695), unless a person set its link `off`, the opt-out; since ADR-1276 only a head in a class, read only while this mode is off, and since the owner decision of 2026-12-26 only the pull requests of an admin (ADR-695).
    Since [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) the hub refuses every session's `github.merge`, so nobody asks a session for one.
    **Open difference:** the legacy slots pin providers of different vendors; the platform runs only Claude Code (ADR-021, [§4 Punkt 6](../KONZEPT.md#k-4-b6)), so both slots run Claude Code on different subscriptions until a second agent software is decided by the owner.
- Mode: `orchestrator`
  - Complete means: The task's main session is the user's main orchestrator ([Idee 34](../KONZEPT.md#k-idee-34), ADR-082 §6); if it is not, the platform initiates that person's step "Make this session my main orchestrator" (E-05).
    From one goal: a plan as packages with dependencies; every package is a **task** of the workgroup with its own main agent (Idee 43), started when its dependencies are done, carrying the modes of the orchestrator's task (§3); helpers use the subscriptions their owner switched on for sessions (E-31) with fallback (ADR-081); gates by `test.run` (and `mac_checks` if chosen);
    an independent review by a child with the role `review`; merge by `merge_lane` if chosen, else by the A38 rules or by a person; a release proposal as `human.approval`.
    Plan, packages and their states are visible in the situation view.
- Mode: `coordinator`
  - Complete means: Picks up issues and mentions for a configured GitHub login and orders created on the platform; drives each through implement, inner review, tests, the A38 steps and leave-draft as tasks; preconditions with override and skip by a person (`human.approval`); duplicate check against open pull requests; a round limit with an assessment and a question to a person;
    conflicts by "Fix conflicts" (ADR-084, merge commit; a rebase stays unbuilt, A2).
- Mode: `merge_lane`
  - Complete means: One lane per repository and base: precheck of a branch against the current base, a train of the waiting branches, renumbering of the repository's registers by a recipe in the repository (run in a test VM), one gate run, then the base moves forward.
    **Following A2 the train updates branches by merge commit** (ADR-084), and the base moves by `github.merge` (with the workgroup's criteria, ADR-094 §6) or, where the workgroup sets no merge rule, by a fast-forward `github.push`.
    A rebasing train, as the local lane does it, is the owner decision D9 (§7).
    A red train names the red tests and the package; nothing is forced.
- Mode: `auto_merge`
  - Complete means: Built by [ADR-695](695-auto-merge-per-task-and-pull-request.md) §10 without a driver of the runner (ADR-820): every pull request linked to the task whose own setting is `inherit` is merged by the platform into an allowed base once every condition of ADR-695 §3 holds on its head, with the organization's merge account, while the workgroup's switch is on;
    never a release pull request, a fork or a protected path.
- Mode: `mac_checks`
  - Complete means: Test runs on macOS VMs of platform Macs (`test.run` kind `macos`), with the result, log and teardown rules of ADR-080; end-to-end runs that need several VMs as one run with a declared size; capacity by the device's core and memory budget.
- Mode: `release_ops`
  - Complete means: A release proposal (version, changes, gates) approved by a person; the build in a fresh VM, signing and notarisation of the built artefact by the driver, deploys to the hosts the workgroup names and the operations checks afterwards, each as an operation with result and log; only with the accesses of §7.
- Mode: `notifications`
  - Complete means: Messages to the person (mail, Telegram) on events the person chose (needs a decision, blocked, done).
    **Messages are content-free** like the pings of [§12 Punkt 5](../KONZEPT.md#k-12-b5): the kind of event, the task's number and a link, never a title, prompt or output.
    A reply does not become an instruction; the link leads to the task, where the person answers as always (ADR-083).
    This amends ADR-020, which built no outside channel.
    Amended by [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) for one case outside this mode: the hosted orchestrator's conversation reaches the Telegram accounts its user linked explicitly, and their texts become prompts signed by the user's agent, pending the owner's E-57 decision; for this mode and for mail the rule stays.
    Amended (2026-12-11, built in stage S2a of [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md), decision 8): a session may send mail as the owner from a mailbox the owner released (`mail.send`), and that mail carries the content the session wrote - it is the owner's own message, not a notification of the platform;
    a personal mailbox writes only in the owner's own tasks (decision 13), and the owner may switch on a confirmation per message.
    Amended (2026-12-11, built in stage S2b of [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md), decision 8): a session may send a Telegram message as the owner with the owner's Telegram account from the agent vault (`telegram.send`), and that message carries the content the session wrote - it is the owner's own message, not a notification of the platform;
    a personal account sends only in the owner's own tasks (decision 13), and the owner may switch on a confirmation per message.
    The notifications of this mode stay content-free.
- Mode: `prod_error_fix`
  - Complete means: Reads new errors of the production logs the workgroup names, records each once, lets the session triage (fix, skip with reason), and fixes in an ordinary task with a draft pull request through the `a38` rules if chosen.
- Mode: `subscription_login`
  - Complete means: Logs in and renews every subscription on the platform device (ADR-090, ADR-092; the mailbox sign-in link exists, ADR-011) and reads the usage of further vendors the legacy tool reads; nothing is transferred from a user's computer.
    Using a further vendor's agent software for sessions is not part of this mode (ADR-021).

### 6. What stays with the user, and how the legacy parts retire
- **At most one Claude session that steers agent.dfx.swiss**: either a platform session made the user's main
  orchestrator (ADR-082 §6; nothing installed, only a browser) or a Claude session on the user's computer with the
  agent tool as its connector (ADR-056, KOR-63).
  The connector is one package with the user's keys, started by that
  session; it runs no service and keeps no database.
  A connector at the hub is not offered: the hub would hold the
  keys and see content (zero knowledge).
  No LaunchAgent, no local database, no tmux, no local test, gate or release.
- **The legacy tool `agent`** retires per building block in three stages: (1) the platform mode is built and
  accepted; (2) the operator switches its own use over and the legacy command prints where the platform does it;
  (3) the command, its loop in the device daemon and its documentation are removed.
  When the last loop is gone, the
  LaunchAgent of the legacy tool is removed from the operator's computer; installs of other developers are theirs to
  remove.
  Every command of the legacy tool is mapped to a mode, a basic function (A19) or "dropped" with a reason in
  the package report; the repository's own instructions (`AGENTS.md`, `CONTRIBUTING.md`) change in the same stage, in a rules pull request of their own (`docs/a38.md`, "Rules documents").
- **Imports first.**
  Platform packages still import legacy modules: the loopback PostgreSQL helper (runner store and
  VM tooling), the signed request text, the mailbox reader of the subscription login, a store error, the legacy hub's
  signing helper and most of the legacy passkey code (relying party, WebAuthn, certificates, encoding) plus the
  record connection ([05-runner.md](../spec/05-runner.md) §1.5, [spec-deviations.md](../spec-deviations.md)).
  They
  are moved into the platform packages, under the coverage gate, before any legacy module is removed.
- **Repositories that use A38** keep working without a break.
  Their guard is a GitHub workflow of the repository
  that runs the guard pinned from this repository (`.github/actions/a38-guard`, `docs/a38-guard.md`); where Actions
  are not available, `agent pr-guard` runs it by hand.
  What is local is the author's side: `agent a38 run`, the report
  comment and the review comments.
  The mode `a38` produces **exactly these comments** (`<!-- DFX-LOCAL-CI:v1 -->`
  report, `<!-- A38-REVIEW:v1 -->` review records, posted with the task's GitHub identity), so a repository's guard
  accepts a pull request from the platform as one from a local author, and no adopting repository changes anything.
  Where a repository has the guard, the guard alone decides Ready (the mode does not call
  `github.ready_for_review` there); where it has none, the mode leaves draft itself.
  **The guard and the A38 author
  commands (`a38`, `local-ci`, `pr-guard`) stay** as a small separate package of this repository for authors who do
  not use the platform; they are removed only when the owner decides that no author depends on them.
  An author who
  wants to switch joins the platform as every user (invitation or direct admission, E-18), connects GitHub (ADR-077)
  and chooses the mode on a task of the repository's workgroup.
- **The legacy hub `agent-core`** is retired by [CUTOVER.md](../CUTOVER.md) §7 (step S12, with the owner's approval;
  no data migration, §9).
  This ADR adds two preconditions: the A38 second review by team members and the coordinator
  no longer go through the legacy hub (the modes `a38` and `coordinator` are accepted), and no device of the operator
  still syncs with it.
  Teams become organizations and workgroups by hand; the team record stays readable from its own
  database; the protocol documents (`PROTOCOL.md`, `RECORD-PROTOCOL.md`, `KEY-PROTOCOL.md`, `PASSKEY-PROTOCOL.md`)
  move to an archive directory.
- **The tooling that builds the platform** is replaced by `orchestrator`, `merge_lane` and `mac_checks` and removed
  after their acceptance; its test devices become platform devices of the operator's organization (D8).

### 7. Accesses are decisions of whoever provides them
- An access is a credential that an organization provides for a mode: a sealed credential of the organization on the
  platform devices that serve the mode (never in a session, a work VM or at the hub in plaintext), used only by drivers
  of tasks that chose the mode, audited per use and revocable at once.
  **Providing it is the decision**: an admin of an
  organization who adds the organization's own credential needs no further approval
  ([E-11](../KONZEPT.md#e-11)).
  A mode without the credential works without that part and initiates the step in the
  task (E-05: the admins are asked to add it).
- **For the operator's organization nothing is assumed.**
  The owner decides each of the following, one by one; until
  then the corresponding part stays unbuilt in operation, not in code:

- Point: D1
  - Access: Apple Developer ID signing and notarisation
  - Needed by: `release_ops` (runner package for own devices)
- Point: D2
  - Access: Production hosts (deploy, operations checks)
  - Needed by: `release_ops`
- Point: D3
  - Access: Production error logs (read)
  - Needed by: `prod_error_fix`
- Point: D4
  - Access: Mailboxes (sending notifications)
  - Needed by: `notifications`
- Point: D5
  - Access: A Telegram bot
  - Needed by: `notifications`
- Point: D6
  - Access: Further subscriptions for helpers (each by its owner's switch, E-31) and further vendors' usage
  - Needed by: `orchestrator`, `a38`, `coordinator`, `subscription_login`
- Point: D7
  - Access: GitHub accounts beyond the user's own (team second review, worker logins of the coordinator; the operator's account is never shared)
  - Needed by: `a38`, `coordinator`
- Point: D8
  - Access: Which of the operator's Macs serve as platform devices for checks (own hardware, ADR-074)
  - Needed by: `mac_checks`, `merge_lane`
- Point: D9
  - Access: A rebasing train with `--force-with-lease` instead of merge commits (A2)
  - Needed by: `merge_lane`

### 8. New contracts and operations (built by the packages of §9)
- `contracts/modes/` (catalogue), `task.mode` (class `write`), routes `GET /v1/modes`, `PUT /v1/tasks/{id}/modes/{mode}`,
  `DELETE /v1/tasks/{id}/modes/{mode}`; device state section `task_modes`; task dependencies for `orchestrator`.
- GitHub (new): `github.ready_for_review` (leave draft), `github.set_draft` (back to draft), `github.review_comment`
  (findings on lines).
- `test.run` kind `macos` (`mac_checks`), `release.*` (`release_ops`), `notify.send` (`notifications`), `error.record`
  and `error.triage` (`prod_error_fix`).
- Each new type gets a class in `contracts/ops/classes.json` (ADR-094) and a guest feature flag for older goldens.

### 9. Build order
Most local work first.
Each package removes the local parts named with it once accepted.

- Step: 1
  - Package: Mode foundation: catalogue, `task.mode` with the quote check, record, web, tool, MCP, harness sections, driver framework, "no default" test
  - Needs: –
  - Then removable locally: – (prerequisite)
- Step: 2
  - Package: `orchestrator` plan and packages · `mac_checks` · `a38` test report · `subscription_login` rest
  - Needs: 1
  - Then removable locally: local A38 runs, browser login and keep-alive, gates on test devices
- Step: 3
  - Package: `orchestrator` helpers, review and release proposal · `merge_lane` · `a38` review runs and Ready · `notifications` (D4, D5)
  - Needs: 2
  - Then removable locally: the package dispatcher and its helpers on local subscriptions, the merge scripts, local review lanes, mail and Telegram acts
- Step: 4
  - Package: `coordinator` pickup and orders · `prod_error_fix` (D3) · `release_ops` (D1, D2)
  - Needs: 1, 3
  - Then removable locally: coordinator loops, error watch, release and operations scripts
- Step: 5
  - Package: `coordinator` duplicates and conflicts
  - Needs: 4
  - Then removable locally: conflict mandate
- Step: 6
  - Package: Retire the legacy tool (imports moved first, the guard package kept) and the legacy hub (CUTOVER §7)
  - Needs: 2–5
  - Then removable locally: the legacy LaunchAgent, its database and dashboard

## Consequences
- A person or an agent chooses a way of working with a sentence, in the web or with the tool; the choice is visible,
  attributed and switched off with one action.
  A task without a choice behaves as before.
- The deterministic parts move from local scripts into runner drivers; the session still only asks, and repository
  code still runs only in VMs.
- New plaintext at the hub: mode names, states and driver states per task (no content).
- The legacy tool and hub stay until each mode is accepted; repositories that use A38 change nothing, and the guard
  package stays for authors outside the platform.
- Accesses stay with whoever provides them; modes are useful without them and say what is missing.

## Alternatives considered
- **Modes as rights profiles** (ADR-094): profiles restrict and are never on by default either, but a mode adds
  behaviour and drivers; mixing them would make a restriction switch on work.
  A mode is never on by itself; its one preselection, `coordinator` where the organization's setting `default_modes` names it, is the creating person's choice ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").
  Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
  Kept separate.
- **Default modes per organization or workgroup**: forbidden by E-32 ("auch nicht per default aktiv").
  The owner's orders of 2026-12-21 and 2026-12-27 amend that for one mode and only as a preselection: `coordinator` where the organization's setting `default_modes` names it (empty by default), which the creating person sees and may decline ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").
  Since the owner's order of 2026-12-24 there is a second one: the hub's own switch-on of `coordinator` in a workgroup whose setting `hub_leads` is on ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
- **Recognising the sentence at the hub**: the hub cannot read prompts (zero knowledge).
- **Switching on by the model without a quote**: a sentence in a repository file or a comment could switch on
  `release_ops`; the quote check is the minimal formal proof that a person asked (E-25: nothing more).
- **Running the legacy tool inside the work VM**: it would keep local loops without platform audit and need platform
  credentials in the VM ([E-08](../KONZEPT.md#e-08): the work VM holds none).
- **GitHub webhooks to the hub**: plaintext events at the hub; the runner reads the state instead.
- **Replies by mail or Telegram as instructions**: a mail sender is easy to forge and the content would leave the
  platform; the link back to the task keeps instructions signed (ADR-083).
  This stays for the mode `notifications`
  and for mail; [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) lets the texts of the hosted
  orchestrator's explicitly linked Telegram accounts become prompts, because there the user's own agent signs them
  and marks them as coming over Telegram - pending the owner's E-57 decision.

## Deviation from DESIGN.md
DESIGN.md §19 (static scripts own lanes, tests and GitHub; models never poll) is kept: drivers are those scripts on
the platform.
The legacy tool's local ledger, daemon and dashboard (DESIGN.md as a whole) are replaced by the platform
stage by stage (§6); until a stage is done, none beyond ADR-001.
