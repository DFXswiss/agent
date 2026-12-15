# ADR-1032: A personal model for subagents, by default like the main agent

Status: Accepted (2026-12-11, decision of that day).
Amends [ADR-641](641-choose-the-model-of-every-task.md) (summary
and §2), [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (§5, `child_model`) and
[ADR-791](791-one-model-and-provider-family-per-session.md) (§2); each carries a dated note that points here.
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the hub switch `AGENT_HUB_CAPACITY_MOVE` named below is removed; a child is always placed by ADR-631 §7, and the refusal of §6 holds as before.

- [KONZEPT](../KONZEPT.md): [E-65](../KONZEPT.md#e-65), [E-50](../KONZEPT.md#e-50), [E-73](../KONZEPT.md#e-73), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: a person has one more setting next to their model, the model of the subagents (`settings.subagent_model_id`, null = like the main agent, the default).
  A child session of `subagent.request` that names no model runs the task owner's subagent model when one is set - before the task's model and the owner's default -, as a required model that is never replaced by another one and that binds the child to its own provider family.
  The hub resolves it once, when it creates the child; a device decides nothing.
  Nobody who never sets it sees any change.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A person wants the main agent of a task on a strong model and the subagents it starts for bounded work (coding,
  research, summaries) on a cheaper or faster one.
  Today that needs a sentence in every prompt: a subagent runs
  another model than its task only when its `subagent.request` names `model_id` (HOT-31).
- The model of a child session is decided in one place, in the hub (ADR-818 §1 and §5): the SQL expression
  `agent_hub.models.access.DECIDED_MODEL` - the request's model, else the task's, both required, else the owner's
  default as a preference -, read by the decision of the child's access (`decide`) and by `child_model` of the
  registration answer (`model_of`).
  "The owner" is the owner of the session row, and a child's owner is the task owner
  (`agent_hub.operations.children.create_child`); the person of the turn decides nothing (ADR-636).
- A child that names no model while its task has none takes the binding of its parent (ADR-791 §2, ADR-818 §11); one
  with a chosen model is bound at its own first order.
- The agent program has helper tools of its own (`Agent`, `Task`) and model slots for them
  (`CLAUDE_CODE_SUBAGENT_MODEL`, 05-runner.md section 10.3).
  On the platform they do not exist: the guest disallows both
  tools for every session (`agent_guest.driver.DISALLOWED_TOOLS`, `agent_guest.sandbox.settings.DENIED_TOOLS`).
  The
  only subagents of the platform are the child sessions of `subagent.request`.

## Decision

1. **The setting.**
   `hub.user_settings.subagent_model_id` (text, null) is the model of a person's subagents; null
   means "like the main agent" and is the default.
   `PUT /v1/me/settings` takes `subagent_model_id` optionally: a
   model sets it, `null` clears it, and without the field the stored value stays (the form of `fallback` and
   `theme`, so a client from before this decision changes nothing).
   A model is checked exactly like `model_id` of
   the same request (`agent_hub.me.routes.check_model`: for `auto` any model the catalog allows for some access
   kind, else a model the chosen access kind allows), else `400 params_invalid` at `/subagent_model_id`.
   A stored
   subagent model is not checked again when a later request changes only the access preference: it stays a required
   model, and a child that no access serves fails visibly (point 3).
   The settings of `GET /v1/me` carry
   `subagent_model_id` only while one is set; the answer of the PUT and the audit row `settings.put` also whenever
   the request named the field (`null` for a cleared one).
   So every answer and audit row of a person who never set
   it is the one of before.
   "Main agent" is the existing `settings.model_id`, unchanged.
2. **The resolution** for a child session of `subagent.request`, first match wins:
   1. the `model_id` its request names (`child_model` of the registration, `hub.session.requested_model`),
   2. the task owner's `settings.subagent_model_id`,
   3. the task's model (`task.model_id`),
   4. the task owner's default (`settings.model_id`).

   Step 2 deliberately comes before step 3: the use is "a strong main agent on the task's model, cheaper children".
   The hub takes step 2 once, in the transaction that creates the child, and keeps it with the child
   (`hub.session.subagent_setting_model`; null for a main session, for a child whose request named a model and while
   the setting is null).
   A later change of the setting changes no existing child; it serves the children created
   afterwards.
   `DECIDED_MODEL` reads `COALESCE(requested_model, subagent_setting_model, task.model_id,
   settings.model_id)`, so the decision of the access, `child_model` of the answer and the device state read one
   source.

   With the role models of [ADR-1012](1012-task-handling-to-do-session-or-orchestrator.md) §4 (switch `task_handling`), merged while
   this decision was built: on a task handled by `orchestrator` the models of the subagents are those of ADR-1012 §4
   (the organization's executor model as a preference, else the binding of the parent or a person's model of the task).
   The hub does not read the personal setting for a child of such a task (`children.setting_model`), so nothing of
   ADR-1012 changes; the resolution above holds for every other task.
   There a role model on the task (`task.model_by_role`) is step 3, after the setting.
   Whether the personal setting should also apply on an orchestrator task, before the organization's executor model,
   is a decision of the owner that is open.
3. **Required, never replaced.**
   A model of step 2 is a required model exactly like a task's model (ADR-641 §2):
   only access kinds whose catalog allows it, never another model.
   A child whose model no access serves fails at its
   start with the existing reasons `model_access_unavailable` or `model_quota_exhausted`.
   On a task pinned to a combination of agent program and provider family (ADR-1027) whose access does not serve the
   setting's model, the existing reason is `combination_unavailable`; the setting is taken there as well, and the
   failure names it in the same way.
   So that the main agent can
   act on it, `child_model` of the registration answer names where the model came from (`source:
   "subagent_setting"`, absent for every other model), and the runner fails the `subagent.request` of such a child
   with a sentence that names the model, the personal setting it came from, the session's failure reason and the
   two ways on: request the subagent again with an explicit `model_id`, or change the setting.
   A child the hub placed on another device than its parent fails its request with the same sentence: the hub lists
   it to the parent's device with `setting_failure` `{model_id, reason}` (`remote_children` of the device state,
   `agent_hub.operations.remote.listing`), and the parent's runner says it
   (`agent_runner.model.orders.listed_setting_failure`).
   The runner only
   reports what the hub named and what happened; it chooses nothing ([E-76](../KONZEPT.md#e-76)).
4. **The binding** (ADR-791 §2).
   A child that runs the subagent setting's model is a child with a chosen model: it
   does not take its parent's binding and is bound with its own first order to the family of that model, like one
   that asks for a model or runs the task's model.
   A child that names nothing while the setting is null behaves
   exactly as before this decision.
5. **To the device.**
   The entry of such a child in `GET /v1/device/state` names the model as `model_id_pref` with
   `model_required: true` (before its binding is listed, and for a start that remembers nothing of the registration
   answer), and the hub lists it no binding of its parent.
6. **Older runners never run such a child on another model.**
   Only a runner that announced `model.access_order`
   takes `child_model` and starts the child on it; an older one reads past the hub's order and would start the child
   on the task's model or its parent's.
   It also does not name `child_model` in its registration, so the hub cannot
   tell whether its request named a model.
   The hub therefore treats such a child by the rule of the task's model since the amendment of ADR-641 of
   2026-12-12 ("the hub places a chosen model, it does not refuse it"), with the feature `model.access_order` in the
   place of `task.model`: the same check (has the device announced the feature), the same reason and the same scope.
   While the requesting device has not announced it, the hub denies that `subagent.request` with
   `model_not_allowed` and creates no child, whatever `AGENT_HUB_CAPACITY_MOVE` says
   (`agent_hub.operations.children.child_device`, `placement.outdated_for_setting`).
   A child the hub places on another device goes only to a device that announced it
   (`placement.device_for`: a device that did not is not eligible).
   The refusal is of that request only: no setting is refused, and no other device or person is held back.
   (Until 2026-12-14 the hub refused the registration with `409 peer_outdated` instead.)
7. **Only `subagent.request` children.**
   The setting is not wired into the model environment of a session:
   `CLAUDE_CODE_SUBAGENT_MODEL` and the other model slots of 05-runner.md section 10.3 stay as they are, and the
   in-session helper tools stay disallowed.
   Nobody wires the setting into them later without a new decision.
8. **The hosted orchestrator** ([ADR-320](320-hosted-orchestrator.md)) is not affected: its profile allows no
   `subagent.request`, so it creates no child.
   No code.
9. **The choices offered** for "Subagents" are the list the main-agent model offers (`models` of `GET /v1/config`
   for the chosen access kind, the same per-access availability) with "Like the main agent" first.
10. **The clients.**
    Web: on the page "Model access" (`/subscriptions/access`, section `model`) a second row
    directly under the existing model - "Main agent" / "Subagents" -, the same components, button and message; no
    new page or section.
    The client names `subagent_model_id` in its request only when the person changed it, so a
    hub from before this decision keeps taking every other save.
    Agent tool: `agent-platform settings set
    --subagent-model <model-id|default>` (`default` clears it), shown by `agent-platform status` next to the model.

## Alternatives considered

- **A personal model per role** (development, review, research ...).
  Rejected: it needs main agents to choose a role
  for every child, which they do not do reliably.
  (The organization's role models of ADR-1012 are another thing: one model per way a task is handled, chosen by the
  hub.)
  The one setting does not stand in its way: what the hub keeps with the
  child (`subagent_setting_model`) is the one model it resolved from the settings, whatever rule resolved it.
- **A model inside the rights profile** (ADR-094).
  It mixes rights with cost and quota, and profiles are snapshots an
  admin maintains for a workgroup, not a person's preference.
- **A subagent model per task.**
  Rejected: more input at every task start for a preference that rarely differs
  between a person's tasks.
- **Nothing new: ask in the prompt.**
  It works today (`model_id` of `subagent.request`), but must be repeated in
  every prompt and is forgotten.
- **Resolve the setting at every decision instead of keeping it with the child.**
  A changed setting would then
  change the model of a child that is not bound yet, and nothing would say afterwards where a child's model came
  from.
- **Tell the parent in the answer of `get_subagent_result`.**
  It needs a change of the guest's contracts and a new
  golden for a sentence the operation's own failure already carries.
- **Refuse the setting while any device of an organization is outdated.**
  One outdated device would hold back the
  setting for everyone; the refusal of point 6 touches only the request that device cannot carry out.

## Consequences

- Hub migration `20261212110636_subagent_model` (both columns, additive: the previous hub code names neither).
- Contracts: `subagent_model_id` in `api/me-settings-put.request.json`, the settings of `api/me.response.json` and
  `api/me-settings-put.response.json` and the audit detail of `settings.put`; `source` in `child_model` of
  `api/device-operations.response.json`; `setting_failure` in `remote_children` of
  `api/device-state.response.json` (`contracts/changes/ADR-1032.md`).
- A child on the subagent setting's model that no access serves fails its start, and its `subagent.request` fails
  with the sentence of point 3 instead of answering the ID of a session that failed.
- A child placed on another device than its parent (ADR-631 §7) is started from its entry of the device state
  (point 5); when no access serves the setting's model there, its request fails with the sentence of point 3 as well
  (`remote_children[].setting_failure` of the parent's device state).
