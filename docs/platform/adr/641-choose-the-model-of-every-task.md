# ADR-641: Choose the cloud model of every task freely, from one list of the platform

Status: Accepted (2026-12-04).
Section 3 superseded by [ADR-791](791-one-model-and-provider-family-per-session.md)
(2026-12-08): a session never changes its model.
Amended by
[ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73): sections 2 and 6 - the hub
resolves the access of a required model and checks the week of its family; the runner carries the hub's order out.
Amended by [ADR-1032](1032-a-personal-model-for-subagents.md) (2026-12-11): summary and section 2 - a subagent that
names no model runs the model of its task owner's setting for subagents when one is set, before the task's model.
Amended on 2026-12-12 (bug fix ordered by the owner, `contracts/changes/TASK-MODEL-PLACEMENT.md`): sections 1, 2 and
5 - the feature gate `task.model` is gone; see "Amendment 2026-12-12" below.
Amended by [ADR-1012](1012-task-handling-to-do-session-or-orchestrator.md) (2026-12-12): sections 1 and 2 - while the
feature `task_handling` is on, a task without a chosen model gets the organization's role model when its first main
session starts (marked `model_by_role`), and a subagent of an orchestrator task without a `model_id`, at any depth,
the executor model (`session.requested_by_role`); both are preferences, not choices: they do not count as chosen for the placement of
section 2 as amended (any eligible device, also one without `task.model`) and are not required, so the access
fallback applies; only a person's model is required and filters the placement.
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the hub switch `AGENT_HUB_CAPACITY_MOVE` named below is removed; the refusal of a subagent of an outdated parent holds as before, and a child is always placed by ADR-631 §7.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the idle time of a session (`SESSION_IDLE_SECONDS`) is the hub's `idle.session_s`, sent in the device state's `decisions`.

- [KONZEPT](../KONZEPT.md): [E-65](../KONZEPT.md#e-65), [E-56](../KONZEPT.md#e-56), [E-50](../KONZEPT.md#e-50), [E-30](../KONZEPT.md#e-30)
- Deviates from DESIGN.md: no
- Summary: a task carries the model a person chose for it (`task.model_id`, null = the person's default `settings.model_id`).
  It is chosen when the task is created (web form, `task create`, `task start`, `window new --model`) and changed with `PUT /v1/tasks/{task}/model`; the main session and every subagent that names no model of its own run on it, as a required model, from their start (ADR-791: a running session keeps its model;
  a change applies to the task's next session) - except a subagent of a task whose owner set a model for their subagents (`settings.subagent_model_id`, ADR-1032, amendment of 2026-12-11): it runs that model, as a required model, before the task's.
  The models one may choose come from one list of the hub, `GET /v1/orgs/{org}/models`, built from the model catalog and the caller's accesses with their quota states: per model and access whether it is offered now and why not.
  Quota and billing follow the model.

Decision for [E-65](../KONZEPT.md#e-65).
(Numbered after its pull request, `adr/README.md`.)

## Context
- A person's model is a setting of the person (`PUT /v1/me/settings {model_access, model_id}`, `user_settings`), sent to
  the device as `model_id_pref` of every session of the person (`agent_hub.sessions.device_state`) and taken by the runner
  only when the catalog allows it for the access it chose (`agent_runner.model.selection.choose_model`), else silently the
  access's default.
  A task has no model of its own; the web form and the tool cannot choose one.
- A subagent may already ask for a model (`model_id` of `subagent.request`): the runner then runs it only on an access
  whose catalog allows that model and refuses otherwise (`Desired.model_required`, `agent_runner.model.access.serves`,
  HOT-31), and an operator subscription that refused a model is left out for it (HOT-26).
- The model catalog (`contracts/model-catalog.json`, ADR-010) lists only the newest Claude models.
  The provider still
  serves older ones (Opus 5, Opus 4.8, 4.7, 4.6, 4.5, Sonnet 5, Sonnet 4.6, Haiku 4.5, Fable 5.1, Fable 5); it offers
  Mythos only to organizations it verified and has retired Opus 4.1, Opus 4, Sonnet 4.5 and Sonnet 4 (the provider's
  model overview and price list, 2026-12-04).
- The quota of a subscription has windows of the whole subscription (5 hours, week) and weeks per model
  (`weekly:<model>`, for example the week of Fable).
  The hub reads Fable's week for "My subscriptions"
  (`agent_hub.models.quotas`, ADR-091 section 3a); the runner counts only the whole windows (`model.limits`), because
  Claude Code changes the model itself when a model's week is used up - which a chosen model must not.

## Decision
1. **The task's model.**
   `hub.task.model_id` (text, null) is the model chosen for the task; null means the person's
   default (`settings.model_id` with `settings.model_access`), as before.
   `POST /v1/tasks` takes `model_id` (also for a
   captured task, which keeps it for its first start, and for `start: true`); `PUT /v1/tasks/{task}/model {model_id}`
   (`task:write`, and only the task's owner: `403 forbidden` for every other writer, because the task runs on its
   owner's accesses and the list of section 4 describes its caller's) chooses or clears it: the audit row
   `task.model {model_id}` (none for an unchanged value), the `task` frame and the hint `reconcile {}` to the devices of
   the task's live sessions (the pattern of `PUT /v1/tasks/{task}/github-identity`).
   A model must be one the catalog
   allows for some access kind (the union of `/v1/config.models`; `PUT /v1/me/settings` checks `auto` with the same
   rule): else `400 params_invalid` at `/model_id`.
   (Until 2026-12-12 choosing a model also passed a feature gate
   `task.model` of the whole organization, `409 peer_outdated`; replaced by the placement rule of the amendment below.)
   A repeated `POST /v1/tasks` must name the
   same model (`409 id_conflict`).
   The task row carries `model_id`; the session row
   already carries the model the session runs on (`model_id`), so both are visible on the task page and in `task show`.
2. **To the device: a required model.**
   The device state names, per session, `model_id_pref` = the task's model when it
   has one, else the person's default, and `model_required: true` when it is the task's model.
   The runner reads it into
   `Desired.model_required` and resolves the access exactly as for a subagent that asked for a model: only accesses
   whose catalog allows the model, in the order of the person's access preference; no access that serves it fails the
   session `model_access_unavailable` (it is never run on another model), a used-up one makes it wait as before
   (ADR-081 section 3).
   A subagent that names a `model_id` of its own keeps it (HOT-31) - at its start, at every resume
   and when the startguard sets a stalled start up again (`prompts.resume.child_model`) -; one that names none runs on
   the task's model (its entry of the device state carries it; until it is listed, the parent's entry).
   *Amended 2026-12-23 ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 5, amendment of that
   day): such a subagent keeps the model the hub decided for its request (`child_model`), which may stand in place of
   its own `model_id` (the base's model of Review 2, ADR-1882); its own counts only when the hub names none.*
   *Amended 2026-12-29 ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 5, amendment of that day): a `child_model` that names no model (`model_id` null) starts the subagent on its program's default; its own model counts only when the answer has no `child_model` (an older hub).*
   (Amended by
   [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) sections 1, 2 and 5, 2026-12-08: the hub resolves
   the access by these rules and names it in the access order of the session's entry; a child gets its order with
   the answer of its registration, so the parent's entry no longer stands in.)

   *Changed 2026-12-08 by ADR-631 section 7 (implementation step 4, #675): for a child whose parent runs on another
   device the entry names, without a task's model, the model its parent runs on (not required), else the person's
   default.*

   *Amended 2026-12-11 by [ADR-1032](1032-a-personal-model-for-subagents.md) sections 2 to 5: "one that names none
   runs on the task's model" holds only while the task owner's setting for subagents is null.
   With a model in
   `settings.subagent_model_id` a subagent that names none runs that model - before the task's model and the person's
   default, as a required model by the rules of this section (only accesses whose catalog allows it; no access that
   serves it fails the session `model_access_unavailable` or, for a used-up one, `model_quota_exhausted`; never
   another model).
   The hub takes the setting once, when it creates the child (`hub.session.subagent_setting_model`),
   and the child's entry of the device state names it as `model_id_pref` with `model_required: true`.
   The main session is not affected: it runs the task's model, else the person's default.*
3. **From the next turn.**
   *Superseded by [ADR-791](791-one-model-and-provider-family-per-session.md)
   (2026-12-08): a session keeps the model and provider family it was bound to at its first resolution; a changed or
   cleared task model applies to the task's next main session, and the runner no longer suspends a session to switch
   its model.
   The text below is the former rule.*
   A main session whose task's model differs from the model it runs on gets the new model at
   its next turn: the runner suspends it while it is idle (the guest action `suspend` of the idle rule, at once instead
   of after `SESSION_IDLE_SECONDS`) and resumes it with the next prompt (`claude --resume` with the new `--model`: the
   same conversation, `agent_runner.prompts.resume`).
   A prompt that reaches an idle session before that suspends and
   resumes it first.
   A working session finishes its turn on its model.
   A session a person's terminal is attached to is
   never suspended by the runner (E-56): it gets the new model once its terminal has left and it was suspended.
   The
   same holds for the session of an orchestrator (`runner.orchestrator`, 05-runner.md section 17.6): a suspend would
   end the orchestrator's keys, so the runner never suspends it for a model, and it gets the new model at its next
   start or resume.
   The hosted orchestrator walks only the pool (ADR-320), so a task's model the subscription catalog
   does not allow leaves it without an access (`model_access_unavailable`), never on another model.
   A
   cleared model (back to the default) applies the same way: an idle main session that was last resolved on its task's
   model and whose model is not the one its next resolution would give for the person's default is suspended and
   resumed on it - when the runner knows the entry the session was last resolved with (a session it has not resolved
   since its own restart keeps its model until its next resume, so a restart or a deploy switches nothing).
   A changed
   personal default (`PUT /v1/me/settings`) switches no running session; it applies at a session's next start or
   resume, as before.
4. **One list: `GET /v1/orgs/{org}/models` (`org:member`, read resource `org.models`).**
   For a task of the organization
   it answers the caller's `default` (`settings`), every model of the catalog in catalog order with `label`, `retires`,
   context window, output limit and list prices, and per access - `subscription` (the caller's own), `operator` (the
   organization's pool as the runner serves it: the DFX subscriptions it is granted and the subscriptions shared with
   it or, while granted, with the operator's pool, ADR-090 section 3, each with its own reading; amended by
   [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md): those the one rule of the list and the
   placement releases for the organization - shared by an owner who is an active member of it, or with the pool by an
   owner with the platform role `operator`), `api_key` (the caller's own), `platform` (DFX access over OpenRouter) -
   `available` and the reason it is not: `not_offered` (the catalog does not allow the model on that access),
   `no_access` (the caller has no such access for the organization), `quota_used_up` with `until` (every subscription
   of that access has used up a window that counts for the model, for Fable the week of Fable) or `not_preferred` (the
   access would offer it, but the caller's access preference `settings.model_access` does not use it: a task walks only
   the accesses of its owner's preference, `auto` all four, `subscription` the own subscription and the pool, `api_key`
   and `platform` only themselves, section 2) or `dfx_setting` (a DFX access, the pool or `platform`, that would offer
   it but the caller's fallback settings bar, as the crossing rules of the hub's decision do - `access.barred`, the
   one implementation the list and the decision share since ADR-818 (the limits the decision reads are the hub's,
   `hub.access_limit`); before, the runner applied them -, ADR-081 section 1: with an own access
   only with `fallback_own_to_dfx`, after a used-up pool `platform` only with `fallback_operator_to_platform`; a
   task's own consent lifts the first rule for that task, which the organization's list cannot see); per model also the
   result for a picker, computed by the hub ([E-58](../KONZEPT.md#e-58)): `state` (`available`, else `quota_used_up` with
   `until` the earliest known release, else `dfx_setting`, else `not_preferred`, else `no_access`, else `not_offered`) and `selectable` (`available` or
   `quota_used_up`: a used-up model may be chosen and its task waits).
   The organization's pool counts only subscriptions the hub's verdict verifies (`agent_hub.subscriptions.verdict`), for both agent programs, as the decision places no session on another one.
   It is built from the
   catalog and from what `GET /v1/orgs/{org}/quotas` reads (`agent_hub.models.quotas`); the caller's own API key is the
   presence of the caller's `anthropic_api_key` record.
   `withheld` lists the models the provider does not offer at all
   with their reason (`verified_organizations_only`, `retired`): a person who asks for one learns why, and the platform
   never runs another model in its place.
   The web client and the agent tool show this list; neither holds a list of
   models of its own.
5. **The catalog grows; labels and withheld models.**
   Every Claude model the provider serves is allowed for
   `subscription` and `api_key` with its list prices; an entry may carry `label` and `retires`; the catalog's `withheld`
   names the models the provider does not offer at all.
   The packaged runner catalog stays equal to
   `contracts/model-catalog.example.json`.
   An older runner reads only the catalog fields it knows; it does not know
   `model_required`, which is why a task with a chosen model is placed only on a device that announced `task.model`
   (amendment 2026-12-12 below).
   The hub that ships with this
   catalog reads the new fields.
6. **Quota and billing follow the model.**
   A required model on a subscription counts the subscription's week of that
   model (`weekly:<model>` whose model names the model's family: Fable, Opus, Sonnet, Haiku) besides the whole windows:
   an own subscription or an operator file whose reading shows that week used up is skipped for the model until its
   reset, and that reset is a release time of the wait.
   A used-up week without a known reset blocks until its
   reading's time plus `PROBE_S` (900 s), the time the runner takes for every unknown release; a newer reading that
   still shows the week used up blocks again, so the session may be tried once per reading interval in between.
   A
   running session on a required model whose week fills up is paused or moved like one whose whole subscription is
   used up, never left to Claude Code, which would change the model itself.
   The hub's state of a subscription for a model is the same rule
   (`quotas.subscription_state(..., family=...)`, generalizing the Fable switch of ADR-091 section 3a).
   Billing already
   counts per model (`usage_model_counter`, ADR-477) at the catalog's list prices, which now exist for every model.
   The
   urgency rule of task 01a2421b (pull request #639: pause by urgency when the remaining quota falls low) applies per
   the figure of the task's model, the state of this rule.
   (Amended by
   [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) sections 3 and 6, 2026-12-08: the week of the
   required model is checked in the hub alone, with `quotas.subscription_state(..., family=...)`; the runner's copy of
   the rule goes.)
7. **The clients.**
   Web: a model picker in the form "New task" and on the task page (tab "Details"), both from the list
   of section 4; the default entry is "Default (settings)".
   Agent tool: `--model` on `task create`, `task start` and
   `window new`, `task model --task <task> --model <model|default>` changes it (the option form of the other `task`
   subcommands such as `task github-identity`), `models [--org]` prints the list.
   The tool checks only the form of a
   model ID; the hub's refusal of an unknown one names `agent-platform models`.
   The hosted orchestrator keeps its
   closed list of commands: it may pass `--model` with `task create`, the list and the change are not on it.
   The
   desktop program "DFX Cloud Task" asks nothing (E-56) and uses the default.

## Amendment 2026-12-12: the hub places a chosen model, it does not refuse it

The feature gate of section 1 refused every chosen model of an organization with `409 peer_outdated` as long as one
active device of it had not announced `task.model` (in production one device with an old runner blocked the choice for
everyone).
The owner ordered the fix: one outdated device must not block the choice for everyone.

- Choosing or clearing a task's model is never refused for a device's runner version: `POST /v1/tasks` and
  `PUT /v1/tasks/{task}/model` keep only their other checks.
- The hub places a task whose model is chosen only on a device that announced `task.model`: its new main session, a
  follow-up, the successor after a failure or a failed start, a move off a failed device or a device short of room
  (ADR-087, ADR-631) and a child a parent whose device runs the model places on another device
  (`agent_hub.scheduler.load.with_model`; a device that did not announce it is not eligible, `outdated` in the
  placement log).
  A task without a chosen model is placed as before.
  The room of a move is computed before the locks
  (`agent_hub.capacity.room.plan`) and remembers whether the model was chosen then (`Plan.model`); under the locks
  `room.pick` takes none of its candidates when that changed meanwhile, so the next session is placed by the scheduler
  with the model and the release jobs ask no release towards such a target.
  A device a platform operator chose for the task
  is a preference ([E-78](../KONZEPT.md#e-78) point 6): one that does not run the model is left like any device that is not
  eligible.
- While no device of the workgroup runs the model, the task waits `scheduling` with the reason `device_outdated`
  (category `waiting_for_device`, no waiting action); it starts by itself once such a device announces the feature on
  its next connection, or once its model is cleared.
  The hub decides; the device decides nothing ([E-76](../KONZEPT.md#e-76)).
- **A subagent** requested while the task's model is chosen never starts on a device that does not run the model,
  whatever `AGENT_HUB_CAPACITY_MOVE` says.
  A subagent the hub accepted before the model was chosen on such a device
  and that still waits to start (`requested`) is ended by the choice like a main session below (`model_outdated`),
  but nothing continues it: a child has no instruction queue of its own to carry over.
  The hub ends it `failed`; what
  the parent sees depends on where the child was placed.
  A child on the parent's own device: that device, which
  answers `get_subagent_result` from its own store, stops it at its next reconcile once the hub no longer lists it, at
  the earliest 60 s after the child was created (`FRESH_S` of `agent_runner.subagents.controller`: a desired state may
  predate the child's start), so the parent reads it `stopped`; a start the device already began may run there on the
  access default until that reconcile.
  A child placed on another device (ADR-631 section 7, while
  `AGENT_HUB_CAPACITY_MOVE` is on): the parent's device holds only its remote record, which takes the hub's `failed`
  (`agent_runner.subagents.remote`), so the parent's waiting `subagent.request` fails with `upstream_error` and a read
  of the child answers `failed`.
  Either way the parent may ask again under this rule.
  One that started keeps its
  device and the model it is bound to.
  When the parent runs on such a device (it started there before the model was chosen
  and keeps running, ADR-791), a subagent of such a parent is refused until the device is updated or the model
  cleared: the registration denies the `subagent.request` with `model_not_allowed` - an existing code, which that
  parent's older runner reads - and creates no child (`agent_hub.operations.children.child_device`,
  `agent_hub.operations.placement.device_for`).
  The hub never places that child on another device: every runner
  without `task.model` predates the remote-child machinery of ADR-631 section 7 (its decision parser refuses the field
  `child_elsewhere`, so the parent would never learn of its child), and the other device starts a child whose parent
  runs elsewhere only while `AGENT_HUB_CAPACITY_MOVE` is on.
  A parent whose device runs the model keeps the rules of
  ADR-631 section 7, its child placed only on a device that runs the model.
- When a model is chosen for a task (`PUT /v1/tasks/{task}/model`), a main session of the task that is placed on a
  device without `task.model` and whose start the hub has not seen begin (`requested`) is ended by the hub - `failed`
  with the hub's own reason `model_outdated` - and its device gets the hint `reconcile`.
  The reason is no start failure
  of the device (not counted by `agent_hub.scheduler.health`, so the device stays a candidate for tasks without a
  model) and no failure the platform answers with an automatic attempt (`agent_hub.sessions.recovery`).
  Its successor
  (`agent_hub.sessions.failover.successor`: a new session ID with the undelivered prompts) is placed for the model - on
  a device that runs it, else it waits `device_outdated` (`agent_hub.models.choice.replace_outdated`); when nothing is
  carried over and a person interrupted the waiting start, none follows and the task continues with the
  next prompt; a start without a prompt (`start: true`) that nobody interrupted gets its successor as well, and so does an
  interrupted start that holds a waiting instruction.
  A start a person stopped is never ended for the model: the
  stop makes it `stopping` at once (`agent_hub.tasks.service.control`), and only a `requested` start is ended
  (`OUTDATED_STARTS`); it ends `stopped`.
  The ended start ran no agent, so the successor does not continue it: its device state names no
  `resume_from` for it (the task's earlier ended session, none for a new task) and no `failovers` entry, and no
  checkpoint is refused because of it (`agent_hub.sessions.derive.ran_no_agent_sql`, also for a session refused for
  lack of capacity or moved off a failed device before it ever worked); its session row
  names `failover_of` with `model_outdated: true`, so the task page and `task show` say it continues on a device that
  runs the model, not after a device failure.
  When the ended start itself continued an earlier session (the successor
  of a session lost with its device, or an attempt of such a chain: `failover_of` set), the successor takes over the
  start's marks (`failover_of` and the pinned checkpoint) and continues that earlier session, as the hub's attempts of
  such a chain do: it is listed in `failovers` of its device with `from_session` = that session (the runner hands its
  interrupted instruction over again), resumes from it, keeps its `cut`, and its row says `model_outdated: false`;
  its first transition still names `model_outdated`.
  The session ID never goes to a second device.
  The device may already
  have begun the start it was sent before the hub sees it leave `requested`: that start may still run there briefly
  on the access default until the device reconciles, and its later reports are refused (the session ended).
  This is
  the case the gate protected against: an older runner would start it on the access default.
  A session that started
  keeps running on the model it is bound to (ADR-791); the model serves the task's next session.
  A new task is placed
  with its model from the start.
  Test runs and CI checks handed to another device never run the task's model: the
  model does not narrow their targets (`agent_hub.handover.target`).

## Alternatives
- **A model per session only.**
  Rejected: a task's next main session (after a stop or a device failure) would lose it,
  and the person chooses for the work, not for one session.
- **Typing `/model` into the running TUI.**
  Rejected: nothing of the runner reaches a pane (ADR-016); suspend and resume
  is the existing way to start the same conversation with other arguments.
- **A list of models in each client.**
  Rejected by the task: one source, the hub's catalog.
- **`GET /v1/config` (`models`) or `GET /v1/orgs/{org}/quotas` instead of a new endpoint.**
  Neither does the job:
  `/v1/config` names the allowed models per access kind for everybody (anonymous, the person's default setting), without
  the person's accesses, their quota for a model or the withheld models; `/v1/orgs/{org}/quotas` names the state of each
  access, not per model.
  `GET /v1/orgs/{org}/models` combines both for one person and one organization and is built from
  their readings (`agent_hub.models.quotas`), not beside them.

## Consequences
- The catalog decides what can be chosen; a model the provider adds is one catalog entry with its prices.
- A task on a model no access of the person serves fails its start `model_access_unavailable` instead of silently
  running another model; the list says beforehand which accesses offer which model.
