# ADR-1882: Review 2 prefers the second program's model once it is accepted, else the base's model

Status: Accepted (2026-12-21, instructions of the task owner on agent.dfx.swiss, platform-verified sender).
Amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 3 (the model of Review 2); builds on [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (the agent programs and their acceptance) and [ADR-021](021-single-agent-software-v1.md) (the attack-suite gate).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: A base of the approval policy may name a preferred Review 2 model with its agent program beside `review2_model`.
  Review 2 must name the preferred model only while its program is ready, else `review2_model`; the release's own facts decide, never a setting or a switch.
  For `develop` the preferred model is `gpt-6.3-astra` of the program `codex-app-server`, and `review2_model` stays `claude-fable-5-2`.
  Today the program is pending, so every gate keeps requiring `claude-fable-5-2`.

## Context

The task owner, 2026-12-21, on agent.dfx.swiss (task `01a297a5`): Review 2 of DFXswiss feature pull requests into `develop` is to run with `gpt-6.3-astra` where the central policy names `claude-fable-5-2`, without a change to Review 1, task defaults, other review scopes, release branches or legacy client choices.

The owner's clarification of the same day, verbatim: „ausstehende Codex-Freigabe soll es automatisch auf fable 5.2 gehen“.
It asks that, while the second program's approval is pending, Review 2 selects and runs `claude-fable-5-2` for both lanes automatically, and prefers `gpt-6.3-astra` automatically once the program is approved and available, as part of the normal Review 2 flow and without a second switch an operator flips.
It supersedes the earlier "no fallback" instruction of the same task for this case only.

What stood in the way:

- The approval policy named one model per base (`review2_model`), checked on every pass lane by the merge, auto-merge, the Ready rule and the merge obligations (ADR-1153, ADR-1298).
- The family `openai` listed only `gpt-5.2-codex` (`agent_hub.agents.programs.FAMILY_MODELS`).
- A review record names only a model the packaged catalog labels and a provider `a38_models.PROVIDERS` knows (KONZEPT E-80), which listed no model of the family `openai`.
- The second program's attack-suite gate record (`images/atk-gate.json`) says `passed: false` for its pinned binary, so no device announces `agent.codex-app-server`.
- ADR-1027 section 6 refuses every subagent of another program, family or access kind than its task's, so a main session of the first program cannot start a review subagent of the second program.

## Decision

1. **The preferred model and the effective model.**
   A base may name `review2_model_preferred: {"model": <model number>, "program": <agent program>}`, only beside `review2_model` and with another model.
   The model Review 2 must name now is the preferred model while its program is ready, else `review2_model` (`approval_policy.effective`, the hub's copy `agent_hub.automerge.rules.policy.effective`).
   `BaseRule.review2_model` carries that one model, so every reader of ADR-1153 decision 3 - the merge's review rule, auto-merge's fact `review2` and its attempt, the Ready rule, the merge obligations and the coordinator's carry-over - requires it without a change of its own.
   Exactly one model counts at a time: a Review 2 of the other model, an `n_a` Review 2 and a Review 2 whose pass lanes name different models are refused with `review_rule=review2_model`, whose sentence names the model.
   A repository's override may not change either key of a central base, and its base takes the central decision.
2. **Ready is a fact of the release.**
   A program is ready for Review 2 when both hold:
   - its acceptance passed: the release's attack-suite gate record passed for exactly its pinned binary - the device's `golden.gate_passed` on `images/atk-gate.json` and `images/versions.json`, the hub's copy `agent_hub.agents.acceptance.GATE`, kept equal by a parity test; it is the fact from which a device announces the program, so no unaccepted binary is ever preferred;
   - a main session of the first program may start a review subagent of the program (`REVIEW_CHILD_PROGRAMS` of `agent_hub.agents.combinations` and of the device's `approval_policy`, kept equal by a parity test); empty today, because ADR-1027 section 6 holds, and it grows only in the change that lets the hub start such a subagent.

   Otherwise the program is pending, with the reason `acceptance` or `review_subagent` (`BaseRule.review2_pending`).
   A gate record or tree that does not read is no acceptance: no device announces the program then either, so nothing could run the preferred model.
   No setting, no feature switch and no environment decides it, so a hub and a device of the same release require the same model, and nobody has to act when the program becomes ready.
3. **No downgrade for anything else.**
   Only `acceptance` and `review_subagent` keep the base's model.
   Once the program is ready, a review defect, a failed session, a missing or unapproved credential of the family, or no device with the program's runtime online never selects the other model: the review subagent fails or waits with the reason ADR-1027 names (`combination_unavailable` with its detail, `model_access_unavailable`), and the merge waits for a Review 2 of the preferred model.
4. **Dispatch names the model.**
   The coordinator's Review 2 job names the model to start the review subagent with (`agent_hub.coordinator.texts.review2_model`), so the session's request, the subagent's recorded model, the record's lanes and the gates agree.
   Outside the coordinator the refusal `review_rule=review2_model` and the Ready rule name it.
5. **Truthful records.**
   A record names the model its review session ran with (KONZEPT E-80); `a38_models` checks every pass lane against the models the hub recorded for the task's subagent sessions, unchanged.
   `a38_models` now knows the provider `OpenAI` for a model number starting with `gpt-` and the label `GPT-6.3 Astra` of `gpt-6.3-astra` (`PROGRAM_LABELS`, kept a subset of the hub's family table by a test).
6. **The family's list.**
   `gpt-6.3-astra` joins the family `openai` with its provider's documented context window of 1,050,000 tokens; the family's default stays `gpt-5.2-codex`.
   Listing it grants no access: a session reaches the model only with the owner's record of the pinned kind, as ADR-1027 says.
7. **When the decision flips.**
   A Review 2 is valid only for the model required by the release that judges it.
   A head whose Review 2 ran with `claude-fable-5-2` before a release made the preferred model ready needs a Review 2 of the preferred model before its merge; the refusal names it, the hub's one-review-per-head rule lets a Review 2 of another model through (ADR-1145 as amended 2026-12-19), and no record is relabelled.
   This keeps both models from counting at once, at the cost of one more Review 2 for the heads open at that release.

## What remains before the preferred model applies

- The acceptance run of the pinned second program passes and records `passed: true` in `images/atk-gate.json`, with the hub's copy in the same change.
- A change lets a main session of the first program start a review subagent of the second program (an amendment of ADR-1027 section 6 by the owner, the per-session program in placement, access, the device state and the guest), and adds the program to both `REVIEW_CHILD_PROGRAMS`.
- [ADR-775](775-production-logs-through-the-hub.md) section 3 keeps a task that read production logs with Anthropic; such a change must decide how a review subagent of another provider is treated there.
- The owner holds an `openai` record that serves `gpt-6.3-astra`, and a device of the workgroup announces the program.

## Consequences

- Production keeps requiring `claude-fable-5-2` for Review 2 into `develop` until both facts of decision 2 hold in a release; nothing else changes for `staging`, `main`, Review 1, task defaults or other repositories.
- The day the facts hold, every gate of that release requires `gpt-6.3-astra` without an operator step, and the coordinator names it.
- A Review 2 of the wrong model, of mixed models or without a model never counts, and its refusal names the model to run.
