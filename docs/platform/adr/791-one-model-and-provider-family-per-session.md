# ADR-791: One model and provider family per session

Status: Accepted (2026-12-08, the owner's decision: "no mixing of DeepSeek with Claude, every session gets a clear
assignment"; the task: "a different model means a new session").
Amends ADR-081 §3 and §4 (moves only inside the
session's provider family) and ADR-010 (selection); supersedes ADR-641 §3 (no switch of a running session's model).
Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §11 (2026-12-09, rule E-73): §2 to §4 - the
hub, not the runner, sets the binding, with its decision of the session's model access, and decides inside the bound
family (also for a child session that takes its parent's binding); the runner's walk and its
`subagents.controller.inherited` are gone.
The runner reads a bound session with its bound model, keeps the hub's
binding with the session and keeps the checks of §5.
Amended by [ADR-1032](1032-a-personal-model-for-subagents.md) (2026-12-11): §2 - a subagent that runs the model of its
task owner's setting for subagents is bound at its own first resolution to that model's family.
Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 12.12.2026): §1 - the
further provider families `openai` and `google`, each with the access kinds `subscription` and `api_key`, separated
exactly like `claude` and `openrouter`.

- [KONZEPT](../KONZEPT.md): [E-65](../KONZEPT.md#e-65), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: every session is bound at its first resolution to the provider family of its access (`claude`: the owner's subscription and API key and the organization's subscriptions; `openrouter`: DFX access over OpenRouter) and to its model; the binding is stored on the runner and on the hub, handed to every device that runs the session (also a successor after a failure) and never changes.
  Selection, resume, failover and fallback serve a session only from its family; a session served across families ends visibly with `model_not_allowed`.

Decision of the owner, numbered after its pull request (`adr/README.md`).

## Context

On 2026-12-07 a session that ran a model of DFX access was later served by an organization's Claude subscription;
every turn ended with `400 The model is not allowed for this session.` and the session looked idle while it swallowed
every prompt.
The chain in the code (develop at 861a62dd):

1. The hub sends a session's model as a preference: `COALESCE(task.model_id, user_settings.model_id)` in
   `agent_hub/sessions/device_state.py`, `model_required` only for a task's model.
   A person's default model is never
   required.
2. Every start and resume walks the access order anew (`agent_runner/model/access.py`, `serves`: every step serves a
   model that is not required).
   A session that started on `platform` while the pool was used up goes back to the pool
   at its next resume (ADR-081 §4 point 5: "the next resume or start resolves anew").
3. On the subscription the model silently falls back to the catalog default (`selection.choose_model`), the resume
   stores no model and the transition omits a null model, so the hub kept showing the model of DFX access next to the
   access `subscription`.
4. The resumed conversation kept sending its model; the gateway checks it against the subscription's allow-list and
   refuses it (`agent_guest/gateway.py`, `model_not_allowed`).
5. Nothing acted on that refusal (`model.revocation` handles `401` and `model_not_in_plan` only).

## Decision

1. **The families.**
   `claude`: the access kinds `subscription` and `api_key` (the owner's own, the operator's pool and
   the shared subscriptions, reported as `subscription`); `openrouter`: `platform`.
   The packaged catalog allows
   disjoint models for them; a model belongs to the family whose kinds allow it.

   *Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 12.12.2026): two
   further families, `openai` (the agent program Codex, `codex-app-server`) and `google` (the Antigravity CLI `agy`,
   `antigravity-cli`, model Gemini 4 Neon), each with the access kinds `subscription` (the owner's ChatGPT plan login,
   the owner's Google AI Pro/Ultra login) and `api_key` (the owner's OpenAI or Gemini API key).
   They are separated
   exactly like `claude` and `openrouter`: disjoint models, the binding of §2 to §4, `model_not_allowed` of §5.
   A task
   is pinned at creation to its program, family and access kind (ADR-1027 §6), so a session's family is known before
   its first resolution; the fallback settings do not apply to these families.*
2. **The binding.**
   The first resolution of a session binds it to the family of the access it chose and to the model
   it chose (none: the family's default, Claude Code's own model): `runner.session.bound_family`/`bound_model_id`
   (runner migration `0078_session_model_binding`).
   The hub binds the session from its first transition that reports a
   model access (`hub.session.bound_family`/`bound_model_id`, hub migration `0101_session_model_binding`); the trigger
   `session_binding_fixed` refuses every change.
   A subagent is a session of its own with its own binding: one that names
   no model and runs no task's model takes its parent's binding (family and model: the parent's binding on the device,
   else the hub's; `subagents.controller.inherited`), so a task never mixes families without a model someone chose;
   one that asks for a model (`model_id`) or runs the task's model is bound at its own first resolution to that model's
   family.

   *Amended 2026-12-11 by [ADR-1032](1032-a-personal-model-for-subagents.md) section 4: a subagent that names no
   model and runs the model of its task owner's setting for subagents (`settings.subagent_model_id`) is a subagent
   with a chosen model as well: it does not take its parent's binding and is bound at its own first resolution - the
   hub's first order with an access, ADR-818 §11 - to that model and its family, also when its parent is bound to the
   other family.
   One that names nothing while the setting is null takes its parent's binding as before.*
3. **Kept for the lifetime.**
   `GET /v1/device/state` names `binding {family, model_id}` for a bound session, and for a
   successor after a device failure or a failed attempt (`failover_of`) the binding of the session it continues.
   The
   runner takes its own stored binding first, else the hub's. Every resolution of a bound session - a resume after a
   pause, a move after a used-up access, the probes of the reconcile step `model_fallback`, a start on another device -
   walks only the kinds of its family (those of the preference, else all of the family in the order of `auto`) and runs
   the bound model as a required model.
   The preference, the fallback settings and the task's consent decide only inside
   the family; a session bound to `openrouter` is already on DFX access, so the crossing rule of ADR-081 §1 does not
   hold it back.
   A new main session of the task after the former ended (not a successor) gets a new binding.

   *Changed 2026-12-09 by ADR-631 section 7 (implementation step 4, #675): for a child whose parent runs on another
   device, whose task has no model and that has no binding of its own, `binding` names its parent's binding (the
   parent's own, else that of the session the parent continues), as a local child takes its parent's binding on its
   parent's device; the child's device drops it for a child whose `subagent.request` named a `model_id`
   (`prompts.resume.requested`).*

   *Amended 2026-12-09 by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §11: the hub binds a local
   child with its first order (the runner path of a local child is gone), and it lists the parent's binding to a child
   on another device only when neither the task nor the child's request named a model (`hub.session.requested_model`,
   ADR-818 §5); the device's drop of a listed binding for a child with a requested model stays as its safeguard.*
4. **No access of the family.**
   A bound session without an access of its family waits like any session on a used-up
   access (ADR-081 §3, a release time, `quota_wait`) or fails `model_access_unavailable`; it is never served from the
   other family.
   The DFX choice of a wait counts only accesses of the session's family.
5. **No silent dead session.**
   A session served across families fails `model_not_allowed` (a new session failure
   reason) and its guest session is stopped: a binding to a model of the other family (refused at
   the resolution), a binding of another family than the session's access, or a `400` of its gateway for a model of the
   other family (`model.usage`).
   A model of the session's own family that a device's catalog does not list (a catalog
   of another release) is no such case: it stays a required model that waits or fails `model_access_unavailable`, and
   its refusal is left as it is.
   No checkpoint of such a session is offered again (`agent_hub.contexts.start_failures.
   conversation`): the entry names `context_refused {object_id, reason: "model_family"}`, and the runner starts a new
   conversation at once and reports the fallback reason `model_family_changed` (its own sentence in the web, not that
   of a failed restore); the new session reads the task's messages, since the old conversation carries the other
   family's model.
   A newer cached checkpoint of a healthy source (one not crossed and of the session's family) is still
   restored, as after a failed start.
   The device that ended the session -
   at a renewal, a start or a resume: every failure with `model_not_allowed` (`sessions.events.fail`) - marks it
   (`runner.session.model_crossed`, runner migration `0078_session_model_binding`) and never restores a cached
   checkpoint of it either, also when the hub held none of its checkpoints yet and so refused nothing.
   A later
   checkpoint of a later session is offered as usual.
   **A conversation keeps its family too:** every offered
   checkpoint names the family of its conversation (`context.family`: its session's binding, else the family of the
   access that session reported; `start_failures.conversation`), and a session bound to the other family - a next
   main session after a changed task model, a recovery attempt - does not restore it but starts a new conversation
   (`model_family_changed`, `contexts.restore._refuse`; the same for a cached checkpoint of a session of the other
   family on the device).
   A checkpoint of a session from before the binding whose model belongs to the other family
   than the access it reported counts as crossed, on the hub and for a cached checkpoint on the device
   (`contexts.restore._crossed_unbound`); on the hub so does one of a session bound to a model of the other family
   than its bound family (migration `0101_session_model_binding` bound such live sessions, section 6), however it
   ended.
   The runner checks this before every renewal of a running session and for every `suspended` one
   (`model.gateways.misbound`).
   The hub gives such a failure no automatic next attempt (`agent_hub.sessions.recovery`):
   a prompt starts the task again in a new session with its own binding.
6. **Sessions that were mis-bound before.**
   Migration `0101_session_model_binding` binds every live session to the
   family of the access it reported and the model it reported.
   A session that already ran across families (a model of
   DFX access next to the access `subscription`) is so bound to a family that does not serve its model, and the runner
   ends it with `model_not_allowed` at its next renewal or check, also while it is paused: its owner sees a failed
   session with its reason and restarts it with a prompt.
   Ended sessions keep no binding.
7. **Visible.**
   `session_row.binding` (null until bound) in every session answer and frame; `agent-platform session
   show` prints it with a sentence (`binding`); the web shows the bound model with its family in the meta line of the
   conversation (`core/sessions/binding.ts`).
   The texts of GitHub follow the repository's rule on vendor and model names
   (they name neither).
8. **No switch of a running session's model** (supersedes ADR-641 §3).
   A changed or cleared task model, like a changed
   personal default, never suspends or switches a running session: the runner's deliverer no longer suspends an idle
   session for a new model (`prompts.deliver`), and the resume runs the bound model.
   The new task model serves the
   task's next main session (after the former ended) and every subagent started afterwards that names no model of its
   own.
   The task page says so where the model is changed.

   *Amended 2026-12-11 by [ADR-1032](1032-a-personal-model-for-subagents.md) section 2: a subagent that names no model
   runs the model of its task owner's setting for subagents when one is set, before the task's model; the new task
   model then serves only the task's next main session.*

## Alternatives

- **Binding at the hub when the session is created.**
  Rejected: the hub does not choose the access (the runner's walk
  over the owner's accesses and their quotas does, ADR-081), so the family of a session without a required model is
  only known at its first resolution, which happens before its agent starts.
- **Make the person's default model required.**
  Rejected: it fixes only the model of the first start; the access family
  of a session without a model would still change at a resume, and the default of the subscription (no model) would
  still be served by DFX access.
- **Hold the refused prompts and move the session back.**
  Rejected: the conversation carries its model; a session that
  was served across families once cannot be repaired in place, and a new session is the clear state the owner asked
  for.

## Consequences

- A session never mixes families.
  When the accesses of its family are used up it waits instead of continuing on the
  other family; a person who wants the other family starts a new session (a new task, or a prompt after the session
  ended).
- `model_not_allowed` is a session failure reason as well as an operation error code; the web shows both with the same
  text of the error catalog.
