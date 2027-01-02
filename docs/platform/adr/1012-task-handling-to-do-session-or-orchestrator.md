# ADR-1012: How a new task is handled – to-do only, one session or an orchestrator session; the role models are a setting of the organization

Status: Proposed (2026-12-12, the owner's order of the same day); amends [ADR-094](094-rights-profiles-and-agent-roles.md)
§1 (the built-in profile `task_orchestrator` restricts only the session it is computed for, section 3) and
[ADR-641](641-choose-the-model-of-every-task.md) §1 and §2 (the organization's role models, section 4).
Meets [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) as section 7 decides (the owner,
2026-12-13).
Section 7 (b) amended by pull request #3390: an orchestrator session runs on the first and the second agent program.
Amended 2026-12-26 by [ADR-796](796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol): what each of the three choices does (section 5) and where each value of the setting applies (sections 4 and 5) stand behind the i symbol.

- [KONZEPT](../KONZEPT.md): [E-82](../KONZEPT.md#e-82), [E-81](../KONZEPT.md#e-81), [E-65](../KONZEPT.md#e-65), [Idee 42](../KONZEPT.md#k-idee-42), [Idee 43](../KONZEPT.md#k-idee-43), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: Whoever creates a task chooses how it is handled: `todo` (only the task, nothing starts), `session` (one session works on it) or `orchestrator` (a main session that writes no code itself:
  the platform's built-in profile `task_orchestrator` refuses every operation and tool that writes or runs code and keeps coordination – subagents, reviews, comments, pull-request reads, merge under the existing merge rule, questions).
  The task stores the choice (`hub.task.handling`), shows it and filters by it.
  The models of the three roles (orchestrator, executor, single session) and the preselected handling of a new task are a setting of the organization (`hub.org_task_handling`, an admin's page); without a row the defaults are DFX's: orchestrator `claude-fable-5-2`, executor and single session `claude-opus-5-5`, handling `session`.
  Everything new is behind the feature switch `task_handling` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Context

- **The order** (the owner, 2026-12-12, [E-82](../KONZEPT.md#e-82)): when a task is created the person decides between
  1. to-do only - just a task, nothing happens (today's capture without an agent, ADR-107);
  2. give it to a session - one session works on it directly (today's task);
  3. give it to an orchestrator session - a session that is forbidden to write code itself; it only coordinates, starts
     executing agents (subagents), accepts their results, runs the reviews and merges.

  Which models play which role is a setting of each workspace (organization); the defaults of a new workspace are
  DFX's: orchestrator `claude-fable-5-2`, executor `claude-opus-5-5`, single session `claude-opus-5-5`.
- **What exists.**
  A captured task (ADR-107) is the to-do: `POST /v1/tasks` with only the `task.meta`, state `idle`,
  status `todo`, its agent starts with the first prompt or `start_agent`.
  Rights profiles (ADR-094) restrict the
  operation types of a session in hub, runner and guest; the built-in `orchestrator` of the hosted orchestrator
  (ADR-320, ADR-763, ADR-912) is a profile of the same kind with the guest withholding the file tools that write.
  A
  task's model (ADR-641) is required for its main session and for every subagent that names none; a subagent's own
  `model_id` is kept as `session.requested_model` (ADR-818 §5).
  Working modes (ADR-098, spec/18) add behaviour to a
  task and never narrow what its sessions may do; the mode `coordinator` (ADR-1417, superseding ADR-840) has the
  hub sequence the task's pull request without a model.
- **Why neither a mode nor the hosted orchestrator's profile.**
  The no-own-code rule narrows a session, which ADR-098
  §1 reserves for a profile, not a mode.
  The hosted orchestrator's profile is the user's agent across tasks: it
  captures tasks through its own tool and may not start subagents or merge (ADR-912); widening it would weaken it, and
  it must keep withholding every platform tool but its reads.
  A task's orchestrator coordinates inside one task with
  the platform's ordinary tools.
- **Why not a plain task profile.**
  The effective profile of a session is the intersection of the task's snapshot and
  every snapshot of its chain of parents (ADR-094 §1): a profile on the task, or on the main session, would bind the
  executing subagents too, and they must write code.

## Decision

### 1. The handling of a task

- `hub.task.handling` (`todo`, `session`, `orchestrator`; NOT NULL, default `session`) is the person's choice.
  The task
  row carries it as `handling` (`api/objects.json` `task_row`); every reader sees it, the clients show it while the
  feature is on (section 6).
- **At creation** (`POST /v1/tasks`, optional `handling`): a captured task (only the `task.meta`, no `start`) is
  `todo`, and only `todo` is accepted for it; a task with its prompt, or with `start: true`, is `session` or
  `orchestrator` - the named one, else the organization's preselected handling (section 4), and `session` when that is
  `todo`.
  The hosted orchestrator's task (`orchestrator: true`) and an analysis (ADR-097) are `session` and accept no
  other value.
  A value that does not fit is `400 request_invalid` at `/handling`; a repetition must name the same value
  (`409 id_conflict`, a repetition without the field matches the stored value).
  The audit `task.create` names it
  (`handling`) when the request named it.
- **Changing it**: `PUT /v1/tasks/{task}/handling {handling}` (`task:write`) while the task has no main session that
  has not ended (`409 conflict`, `detail.reason: "running"` otherwise): a running session never changes its rights or
  tools under its feet, and the next main session takes the new handling.
  `todo` → `session`/`orchestrator` chooses
  how the agent will work before the first prompt; `todo` is accepted only for a task that never had a main session
  (`409 conflict`, `detail.reason: "started"`): a task that had an agent is never a to-do again, so its next prompt
  always runs with a handling of `session` or `orchestrator`.
  The hosted orchestrator's task and an analysis keep `session` (`403 forbidden`, `detail.reason`
  `orchestrator` / `analysis`).
  Audit `task.handling {handling}` (none for an unchanged value), the `task` frame.
  A
  change between `session` and `orchestrator` of a task whose model the hub stored as a role model
  (`hub.task.model_by_role`) stores the new role's model in the same transaction (audit `task.model`, section 4).
- **Every task gets its handling explicitly**: `POST /v1/tasks` and the task a `person.request` captures (ADR-351,
  `todo`) name it in their insert; the column's default `session` stays only so that the previous hub code, which
  does not know the column, can still write tasks during a rolling deploy.
- **The first agent of a to-do**: the first prompt of a `todo` task (or `start_agent`) starts it as `session`, with
  the role model of section 4 when it has no model - the person chooses `orchestrator` with the change above before,
  in the web on the task page and in the tool with `task handling`.
  The change is part of the start's transaction and
  audited as `task.handling`.
- **Migration**: every task that never had a session becomes `todo` (they are captured tasks, ADR-107), every other
  `session`.
  The previous hub ignores the column and writes the default.

### 2. The no-own-code rule is the platform's: the built-in profile `task_orchestrator`

- **Built in, not assigned.**
  The built-in profile `task_orchestrator` holds the operation types of the classes
  `read`, `delegate`, `ask`, `review` and `merge` (`contracts/ops/classes.json`, ADR-094 §2) - without the deploys
  of the class `merge`, `cloudflare.pages_deploy` and `cloudflare.pages_rollback` (`profiles.model.DEPLOYS`: the
  order names merges, not deploys) - and, of the classes
  `write` and `run`, only those that coordinate: `github.comment`, `github.create_issue`, `github.update_issue`,
  `github.update_pull_request`, `github.rerun`, `task.mode`, `task.set_title`, `browser.open`, `browser.close`
  (`agent_hub.profiles.model.COORDINATION_WRITES`; the profile is built in `agent_hub.profiles.model.BUILTIN`).
  It lacks everything that writes or runs code:
  `github.commit`, `github.push`, `github.rebase`, `github.merge_base`, `github.create_branch`,
  `github.create_pull_request`, `test.run`, `workvm.request` and `workvm.release` (and with them every work VM tool:
  `workvm_exec`, the builds and runs, `workvm_sync`), `mac.request`, `mac.release`, `security.report`, `web.request`,
  `telegram.send`, the right `browser.input`, and every new type of the classes `write` and `run` until it is named
  here.
  Its reach is `all` (ADR-089).
- **Computed for the main session, never inherited.**
  The effective profile of a session
  (`agent_hub.profiles.store.effective_many`) adds `task_orchestrator` as the innermost snapshot of a **main session of
  a task whose handling is `orchestrator`**, computed from the task's handling when it is read, not stored on a row:
  every way that creates a main session (a follow-up, the carry-over of a prompt, a failover, a recovery) gets it
  without a code path of its own, and a later change of the handling applies only to the next main session (section
  1).
  The intersection with the task's own snapshot stays (a person may narrow further), and the name stays
  `task_orchestrator`; runner and guest do not decide by that name (rule E-76, below).
  A child of such a session takes its rights from the task's
  snapshot and its own chain **without** the computed profile: the executing agents write code, review children review
  and so on.
  This amends ADR-094 §1 ("no session ever has more than an ancestor") for this one built-in: the ceiling of
  a child is still the task's snapshot and the task owner's rights (A1, E-11), never more than a session of the same
  task without the handling would have.
- **Only the handling gives it.**
  `PUT /v1/tasks/{task}/agent-profile` refuses the name (`403 forbidden`, `detail.reason:
  "task_orchestrator"`, like `orchestrator`, ADR-320 §3), and `subagent.request` with `profile: "task_orchestrator"`
  is denied (`rights_denied`).
  A child profile named by an orchestrator session is checked against the ceiling
  without the computed profile (H2b of `agent_hub.operations.register`), so it may start a child with `development`,
  `review` or `merge`.
- **Three checks, the hub's binding** (ADR-094 §3), **the hub decides** (rule E-76; amended after the second review of
  #1012):
  - *Hub*: H2b refuses every type the effective profile lacks (`denied`, `rights_denied`); the registration's answer to
    a `subagent.request` of an orchestrator session always carries the child's effective profile (`child_profile`,
    null for every right), so the runner starts the child with its own rights and never with its parent's.
    It also decides what runner and guest apply beyond the types (`agent_hub.profiles.model.APPLIED`): the profile it
    sends for a device (`agent_hub.profiles.device_state.device_json`: the device state's `agent_profiles` and
    `child_profile`; `contracts/common.json#/$defs/device_agent_profile`) carries for `task_orchestrator`
    `withheld_tools: ["Edit", "NotebookEdit", "Write"]`, `brief: "orchestrator_session"` and `children_at_hub: true`.
    The computed profile is the main session's alone, so no child gets them from it.
    Since the amendment of ADR-094 §1 of 2027-01-02 every profile that may open or change a pull request carries
    `children_at_hub` alone, also that of a child, so that the hub checks the reviewer it starts.
    Only a runner that announced `profile.tools` gets the fields; an older runner's parser refuses unknown fields of a
    profile.
  - *Runner*: refuses the types and the work VM and browser tools by the profile the hub sends (unchanged); for a
    `subagent.request` with a `profile` of a session whose profile carries `children_at_hub` it leaves the ceiling
    check to the hub (`agent_runner.profiles.model.ceiling_at_hub`, `agent_runner.profiles.check`); it hands
    `withheld_tools` and `brief` to a guest with the change `ADR-1012-tools` and to a new VM
    (`agent_runner.profiles.session_request`), never `children_at_hub`.
  - *Guest*: withholds the file tools that write (`Edit`, `NotebookEdit`, `Write`) from a session whose profile names
    one of them in `withheld_tools`, and its PreToolUse hook denies them (`agent_guest.profiles.writes_files`), so no
    file in its workspace - `repos/` included - is written by it; `Read`, `Glob`, `Grep` and `github.checkout` stay, it
    reads code.
    It does not know the name `task_orchestrator`.
    Unlike the hosted orchestrator it keeps every platform tool that stands for an allowed type and its reads
    (`get_subagent_result`, `list_operations` and the others).
  - *Older devices*: a runner without `profile.tools` gets the profile without the fields; its guest decides as its
    golden was built - a guest with the change `ADR-1012-guest` withholds the file tools of `task_orchestrator` by name
    and gives the brief, a guest before it offers the file tools and gives no brief.
    A guest without `ADR-1012-tools` behind a new runner likewise gets the profile without the fields and decides as
    its golden was built.
    Such a guest's session may write files in its own workspace, but nothing it writes leaves it, because commit, push,
    test runs and the work VM are refused by hub and runner.
    A new runner behind a hub without this change gets no `children_at_hub` and checks a child profile with `within`,
    so an orchestrator session's `development` child is refused locally until the hub is updated.
- **The brief.**
  The harness names the section "Orchestrator session" of `images/harness/RULES.md` to a main session
  whose profile carries `brief: "orchestrator_session"` (`agent_guest.harness`), like the analysis and
  hosted-orchestrator briefs: coordinate, start one executing subagent per piece of work (`profile` `development`),
  have its result reviewed by review subagents, give `review.verdict`, comment, and merge only under the repository's
  merge rule and the person's order.
  Since #3125 the brief is the block "You coordinate this task and write no code" of `RULES.md` and the topic `orchestrator-session` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).

### 3. Who reviews and merges

The orchestrator session may give `review.verdict` and request `github.merge`: the merge rules of the workgroup
(ADR-094 §4, verdicts of review sessions, green checks, approvals) decide as for every session, and the harness rule
"merge only when your instruction asks for it" stays.
Changed by [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (2026-12-16): no session merges, the orchestrator session neither; the hub refuses every session's `github.merge` and merges itself (by class or under a person's merge order), else a person merges.
Changed again by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21): the orchestrator session marks a finished pull request ready and asks the hub's merge request with `github.merge`; the hub's executor merges.
The mode `coordinator` (ADR-1417, superseding ADR-840) can be switched on for such a
task as for any other; the hub gives the task's main session its jobs, such as fixing findings, which an
orchestrator session delegates to a subagent.

### 4. The organization's setting: role models and the preselected handling

- `hub.org_task_handling` (one row per organization, none by default): `orchestrator_model`, `executor_model`,
  `session_model` (model IDs) and `default_handling` (`todo`, `session`, `orchestrator`), `set_by`, `set_at`.
  Without
  a row the hub answers and applies the defaults of DFX (`agent_hub.handling.settings.DEFAULTS`): `claude-fable-5-2`,
  `claude-opus-5-5`, `claude-opus-5-5`, `session`.
  Since the amendment of 2026-12-23 below they are `claude-fable-5-2`, `claude-opus-5-6`, `claude-opus-5-6`, `session`.
  The release that brings that amendment ships with the former `claude-opus-5-5`, `claude-opus-5-5`; the 5.6 values follow with a later change (rollout amendment of 2026-12-23 below).
  Since the rollout was carried out on 2026-12-24 (#2367) they are `claude-opus-5-6`, `claude-opus-5-6`.
- `GET /v1/orgs/{org}/task-handling` (`org:member`, read resource `org.task_handling`): `{settings, defaults,
  stored, set_at}` - the setting in effect, DFX's defaults, whether a row exists, and when it was set (null without).
  `PUT /v1/orgs/{org}/task-handling` (`org:admin`) with all four values: a model must be one the catalog allows for
  some access kind (the rule of ADR-641 §1, `400 params_invalid` at the field), a handling one of the three
  (`400 request_invalid`); an unchanged value writes nothing; audit `org.task_handling` with the changed values.
  The
  old row is kept in `hub.row_history` (E-66).
- **Where each value applies** (the settings page says it next to each field):
  Amended 2026-12-26: the settings page says it behind the i symbol beside each field, not visibly (criterion C15).
  - `session_model`: the task's model (ADR-641 §1) of a task handled by `session` whose first main session starts
    without a model the person chose - created with its prompt or `start` (whether the request named the handling or
    the organization's preselection gave it), or a to-do at its first prompt: stored on the task as if chosen, so the
    task page shows it and the person changes it as before.
    The hosted orchestrator's task and an analysis keep the
    owner's default.
  - `orchestrator_model`: the same for a task handled by `orchestrator`, so the no-code profile never runs on a model
    the organization did not choose for that role.
  - `executor_model`: the model of every subagent of an orchestrator task that is requested without a `model_id`, at
    any depth - a child of the orchestrator session and a child of a subagent that runs on the executor model: the hub
    stores it as the child's requested model (`session.requested_model`, ADR-818 §5) marked `requested_by_role`, so
    the child prefers it - not required, like a role model (see "A preference, not a choice" below); a `model_id` of
    the request wins and is required, and a child of a subagent whose request named its own model inherits that
    model's binding as before (ADR-791), unless a person chose the task's model, which it then runs on (required,
    without its parent's binding, `access.CHOSEN_MODEL`); only where the task's combination allows the executor model
    (section 7).
  - `default_handling`: the choice the web dialog preselects once it has read the setting, and the hub's handling of
    a task with a prompt that names none (`todo` preselects to-do in the web; the hub then takes `session`).
    A client
    that has not read it, and the agent tool without `--handling`, send no handling and leave the choice to the hub.
    The setting applies at the moment named; a change never changes an existing task or a running session (ADR-791).
- **Whose model it is.**
  `hub.task.model_by_role` is true while the task's model is one the hub stored as a role model.
  A change of the handling between `session` and `orchestrator` (section 1) then stores the new role's model, with the
  feature on and a role model set, else the model stays; `PUT /v1/tasks/{task}/model` (the person's choice, also of
  the same model) clears the mark, and `model_id` of `POST /v1/tasks` never sets it, so a model a person chose always
  stays.
- **A preference, not a choice.**
  A model the hub chose - the role model it stored on a task (`model_by_role`) and the
  executor model of a subagent of an orchestrator task at any depth (`hub.session.requested_by_role`) - is a
  preference, like the
  owner's default; a model a person chose (`model_id` of `POST /v1/tasks`, `PUT /v1/tasks/{task}/model`, `model_id`
  of a `subagent.request`) is a choice.
  Since ADR-641 §2 as amended 2026-12-12 (pull request #1011) no device's
  features decide whether a task may have a model; a role model is stored whatever the devices announced.
  For the
  placement it does not count as chosen (`agent_hub.scheduler.load.task_model`): the task goes to any eligible device,
  also one that has not announced `task.model`, and never waits `device_outdated` for it; a subagent of its session is
  never refused `model_not_allowed`.
  The device state names it as `model_id_pref` without `model_required`, and the
  access decision does not require it (`agent_hub.models.access.REQUIRED_MODEL`), so the fallback of the owner's
  settings applies (`fallback_own_to_dfx`, `fallback_operator_to_platform`) and an access that cannot run it serves
  the session on its own default.
  A person's choice clears the mark and is required and placed as ADR-641 says.
- **Amendment of 2026-12-23** ([KONZEPT E-99](../KONZEPT.md#e-99),
  [decisions/CLI-355.md](../decisions/CLI-355.md) decision 9 and its amendment, pull request #2229): DFX's
  `executor_model` and `session_model` are `claude-opus-5-6`; `orchestrator_model` stays `claude-fable-5-2` and
  `default_handling` `session`.
  The values above ("`claude-opus-5-5`, `claude-opus-5-5`") were DFX's defaults until then.
  An organization's row keeps the models it names, also the 5.5 model (its own choice), and a task or subagent keeps
  the role or executor model it was stored with; the change applies to what the hub stores from then on.
  A role model is passed to the runner by ID, so the runner passes such a model only to a guest whose golden's
  program knows it, by the hub's rule `decisions.model_guest_changes`.
  The hub binds a session with a role or executor model (`model_by_role`, `requested_by_role`) with its first order
  that names an access (ADR-791), and the runner treats a binding as required: on a VM whose golden does not know the
  model the start fails visibly (`agent_start_failed`, details `step: model`, `model_guest_change`), as for every
  required model.
  Only a model that reaches the runner as an unbound preference is left out (`model_guest_unsupported`), a guard that a
  hub and runner of this change do not reach; so no VM of an older golden may run when the value is released.
- **Rollout amendment of 2026-12-23** ([decisions/CLI-355.md](../decisions/CLI-355.md) decision 9, #2346): the release that brings the amendment above ships with DFX's former `executor_model` and `session_model` `claude-opus-5-5`; a later change sets `claude-opus-5-6`, once every runner device is updated.
- **Rollout carried out on 2026-12-24** (#2367): DFX's `executor_model` and `session_model` are `claude-opus-5-6`, as the amendment above says.
- **Amendment of 2026-12-27: the preselected working modes** ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The default is a setting").
  A fifth value, `default_modes`, lists the working modes the clients preselect for a new task: empty (DFX's default) or `coordinator`.
  `GET` answers it in `settings` and `defaults`.
  In `PUT` it is optional, and a request without it keeps the stored one, so a client of before changes the four values above without touching it; an unknown mode is `400 request_invalid`.
  The audit names it flat, as `coordinator` or `none`.
  The hub switches no mode on by it: the web dialog ticks the mode and `task create` names it, and the person may decline it.

### 5. Clients

- **Web.**
  The dialog "New task" / "Task erfassen" offers the three choices as one group of three options
  ("To-do only", "One session", "Orchestrator session", each with one sentence), preselected with the organization's
  `default_handling` once it is read (before, and after a failed read with "Try again", no option is selected and no
  handling is sent: the form "New task" sends the task with its prompt and the hub decides, the capture dialog
  captures a plain to-do and starts no agent); "To-do only" sends no prompt (a captured task), the other two send `handling`.
  Amended 2026-12-26: the sentences of the three choices are not visible; they stand behind one i symbol beside the name of the group (criterion C15).
  The task page
  (tab "Details") shows the handling and, while no main session runs, lets a writer change it.
  The task overview shows
  the handling in a column and filters by it.
  The page "Task handling" (`/o/:org/settings/task-handling`, an admin
  edits, a member reads) shows the four values with the defaults and where each applies (section 4); the models come
  from `GET /v1/orgs/{org}/models` (ADR-641 §4).
  Amended 2026-12-26: where each value applies is not visible; it stands behind the i symbol beside its field (criterion C15).
  Amended 2026-12-27: the page shows the preselected working modes as a fifth value, and "New task" ticks them (section 4).
  Every page keeps the calm-page and colour rules (06-web.md §12.3a,
  §12.3c).
- **Agent tool.**
  `task create`, `task start` and `task capture` take `--handling todo|session|orchestrator`
  (`task capture` only `todo`); `task handling --task <task> --handling <value>` changes it; `task show` and `task
  list` name it; `org task-handling [--org <org>]` prints the setting and `org task-handling --set
  orchestrator_model=… …` changes it (an admin).
  Without `--handling` the tool sends no handling: the hub applies the
  organization's preselection and role model.
  The tool asks the hub's switch first, like work management (ADR-906 §11).
  Amended 2026-12-27: `org task-handling` shows and sets `default_modes` (`none` or `coordinator`), and `task create` reads it unless `--no-coordinator` is given (section 4).

### 6. Behind the feature switch `task_handling`

The repository's mechanism is the versioned file `src/agent_hub/features.json` (ADR-906 §11): `task_handling` has
one line per environment there; switching it on in an environment is a one-line change of that file in a pull
request, and the release pull requests carry it along `develop` → `staging` → `main` (ADR-758).
While it is off:

- the hub refuses `handling` in `POST /v1/tasks` (`400 request_invalid` at `/handling`, `agent_hub.tasks.fields`-like
  refusal) and serves neither `PUT /v1/tasks/{task}/handling` nor the routes of section 4 (`404`); it applies no role
  model and no preselection of the organization (a stored row included); a new task's handling is `todo` for a
  captured task, else `session`;
- the clients read `features.task_handling` of `GET /v1/config` and show nothing of this ADR; the agent tool refuses
  the new options with one sentence;
- what exists stays: a task whose handling is `orchestrator` keeps its profile and its executor model (switching a
  feature off never widens a session's rights).

### 7. With the agent programs of ADR-1027 (the owner's decisions of 2026-12-13)

[ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) ([KONZEPT E-81](../KONZEPT.md#e-81)) pins every
new task to an agent combination - program, provider family, access kind - and gives a workgroup a default combination
that may name a model.
Both features choose a new task's default model and both decide what an orchestrator task can
run, so the owner decided how they meet:

- **(a) A workgroup default that names a model wins.**
  It is the more specific rule, set by an admin of the
  workgroup, so a task that names no model takes it as ADR-1027 stores it (`hub.task.model_id`, a choice: required
  and placed by ADR-641 §2 as amended); ADR-1027's semantics stay unchanged.
  The organization's role model of section
  4 applies only when the task gets no model from the person or from that default (`agent_hub.tasks.service
  ._role_model` runs after `_pin_for_new_task`).
- **(b) An orchestrator session runs the first and the second agent program** - exactly like a captured task, an analysis, a window and the hosted orchestrator (ADR-1027 section 13; amended by pull request #3390).
  The computed profile `task_orchestrator` narrows the platform tools and the program's own tools of either program, and its subagents are sessions of the task's program.
  One exception: where the hub chose the task's program, a subagent that names no model may run the other one of the two, by the hub's choice ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 5, "One choice across both agent programs").
  `POST /v1/tasks` with `orchestrator` (named or the organization's preselection) and the third `agent_program` is `400 request_invalid` at `/agent_program`, and a workgroup default of the third program gives it the creator's current access chosen among the first and the second program ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 5).
  `PUT /v1/tasks/{task}/handling` makes no task pinned to the third program an orchestrator task (`409 combination_unavailable` with `detail.reason` `profile`, ADR-1027's detail of such a session).
  `session` and `todo` work with any program.
- **(c) A model the hub chooses fits the task's combination.**
  A role model, and the executor model of an
  orchestrator task's subagent, is stored only where the task's combination allows it (`combinations.model_allowed`,
  `agent_hub.handling.settings.fits`): at the creation, at a to-do's first agent, at a change of the role and at a
  subagent's registration.
  Otherwise none is stored and the task or subagent runs as it would without one (ADR-1027's
  own default) - so a task pinned to Codex never carries a Claude model, and neither does one on DFX access, whose
  catalog runs other models.

## Consequences

- An orchestrator session can coordinate but cannot commit, push, run tests or a work VM, or write a file: the hub
  refuses it whatever the model does, and every refusal is in the audit.
- Plaintext at the hub: the handling of each task and the organization's four values (codes and model IDs, no
  content).
- A task captured as to-do and started with a prompt runs as one session on the organization's single-session model
  unless a person chose the orchestrator or a model first.
- A role model and an executor model are preferences (section 4): a person's choice of a model stays the only model
  that is required and that filters the placement.
  So the DFX-access fallback of the owner's settings still applies
  to a task nobody chose a model for, and a device with an older runner (no `task.model`) keeps running such tasks -
  the organization's role models change which model a session prefers, never whether it can run at all.

## Open

- A preselected handling per workgroup or per person (today: per organization).
- A model per role in a workgroup's own setting.
- Moving a running main session between `session` and `orchestrator` (today: only between sessions).

## Alternatives considered

- **A working mode `orchestrator`** (the catalogue entry of ADR-098 §1): a mode adds behaviour and never narrows a
  session; the rule here is a restriction, which is a profile's job.
  The mode stays free for the "plan, packages,
  helpers" driver of ADR-098.
- **Reuse the hosted orchestrator's profile `orchestrator`**: it may not start subagents, review or merge, and the
  guest withholds every platform tool but its reads; widening it would widen the user's hosted orchestrator too.
- **A profile on the task or on the main session's row**: inherited by every child (ADR-094 §1), so the executing
  agents could not write code; a stored snapshot on the main session would also need every path that creates a main
  session to write it.
- **Resolving the role models at read time in the access decision** (`agent_hub.models.access.DECIDED_MODEL`, the
  device state): the role model would not be visible on the task, the person could not change it per task, and the
  feature switch would have to reach SQL used by every session.
