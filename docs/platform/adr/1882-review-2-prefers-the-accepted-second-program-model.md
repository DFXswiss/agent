# ADR-1882: Review 2 prefers the second program's model once it is accepted, else the base's model

Status: Accepted (2026-12-21).
Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) (2026-12-21): the raise of the hub's minimum runner version to 7 is withdrawn; while the minimum is below 7, the preferred model takes effect only once the GitHub gates that read it no longer run on a runner.
Amended again by ADR-1932 (2026-12-21, WP-29c): the merge pre-check no longer reads it, and a runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), fails closed.
Amended on 2026-12-22 (section "Amendment of 2026-12-22"): the runner judges no subagent's model; the hub's check H4b alone does.
Amended by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The hand-back": the guard's order of a Review 2 of another model reaches a task in the working mode `coordinator` for a pull request it handed back.
Amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 3 (the model of Review 2) and, for one narrow case, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6 (the pin of a task's sessions); builds on [ADR-021](021-single-agent-software-v1.md) (the attack-suite gate) and keeps [ADR-775](775-production-logs-through-the-hub.md) section 3.
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): the amendment of 2026-12-21 below ("the reviewer never starts on its parent's device") is today's state, an open deviation, never a rule.
The parent's device is a candidate like any other once its runner starts a hub-placed child with its own program; package ML-17 of [runner-host-inventory.md](../runner-host-inventory.md) ends it (its open point d).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: A base of the approval policy may name a preferred Review 2 model with its agent program beside `review2_model`.
  The hub alone decides which model Review 2 must name now: the preferred model once the release's acceptance names its program accepted, else `review2_model`.
  The device's gates take that decision from the device state, and a review subagent of the accepted program for a task of the first program runs with its own combination.
  For `develop` the preferred model is `gpt-6.3-astra` of the program `codex-app-server`, and `review2_model` stays `claude-fable-5-2`.

## Context

Review 2 of feature pull requests into `develop` is to run with `gpt-6.3-astra` instead of `claude-fable-5-2`, without a change to Review 1, task defaults, other review scopes or release branches.
While the second program's acceptance is pending, Review 2 keeps running with `claude-fable-5-2` for both lanes, automatically and without a step of an operator; once the program is accepted, Review 2 runs with `gpt-6.3-astra`, again automatically.

What stood in the way:

- The approval policy named one model per base (`review2_model`), checked on every pass lane by the merge, auto-merge, the Ready rule and the merge obligations (ADR-1153, ADR-1298).
- The family `openai` listed only `gpt-5.2-codex` (`agent_hub.agents.programs.FAMILY_MODELS`).
- A review record named only a model the packaged catalog labels and a provider `a38_models.PROVIDERS` knows ([KONZEPT E-80](../KONZEPT.md#e-80)).
- The second program's attack-suite gate record (`images/atk-gate.json`) does not pass for its pinned binary, so no device announces `agent.codex-app-server`.
- ADR-1027 section 6 refuses every subagent of another program than its task's, so a main session of the first program cannot start a reviewer on the second program.

## Decision

1. **One model at a time.**
   A base may name `review2_model_preferred: {"model": <model number>, "program": <agent program>}`, only beside `review2_model` and with another model; the program is one that runs review subagents (`codex-app-server`).
   Review 2 must name exactly one model on every pass lane: the preferred model while its program is accepted, else `review2_model`.
   A Review 2 of the other model, an `n_a` Review 2 and a Review 2 whose pass lanes name different models are refused with `review_rule=review2_model`, whose sentence names the model.
   A repository's override may repeat the preferred model or leave it out, never change it.
2. **The hub decides from the release's acceptance** ([KONZEPT E-76](../KONZEPT.md#e-76), [ADR-820](820-a-device-decides-nothing.md)).
   The release records the attack-suite result of each pinned further program in `images/atk-gate.json`; a device announces a program only from it.
   `scripts/acceptance_record.py` generates the hub's artifact `src/agent_hub/agents/acceptance.json` from that record with the device's own check (`golden.gate_passed`): the programs accepted for exactly their pins.
   `tests/platform/hub/agents/test_acceptance_record.py` fails while the artifact differs from what the script writes, so nobody edits it and the record has one source.
   The hub reads the artifact once per process and decides the model of every base (`agent_hub.automerge.rules.policy.decide`); an artifact that does not read accepts nothing.
   No setting, feature switch or environment decides it, and nobody has to act when a program becomes accepted.
3. **The device takes the decision.**
   The device state names it per base with a preferred model (`review2_models`); the device's gates - the merge's review rule, the auto-merge attempt, the Ready rule, the facts of a merged pull request - take it from there (`agent_runner.github.review2_decision`) and decide nothing of their own.
   While the device state names no decision for the base - before the first device state, from a hub before this decision, which sends no field, or without an entry for the base - they refuse visibly (`review_unreadable` with `decision_missing review2_models`, [ADR-820](820-a-device-decides-nothing.md) sections 4 and 5) and never take a model of their own, also not the base's `review2_model`.
   A base without a preferred model needs no device state.
4. **The reviewer of an accepted program.**
   A `subagent.request` of a session of a task of the first program that asks with the rights profile `review` for the preferred model of an accepted program gets a child that runs that program with its own combination (`hub.session_combination`, migration `20261221084416_session_combination`); the task and every other session of it keep the task's pin.
   The child's access is the task owner's own record of the program's family - the subscription where there is one, else the API key -, opened like that of any session of the program; no credential is copied.
   The hub refuses such a request with `combination_unavailable`, never with another model, when the task has read production logs (ADR-775 section 3: its sessions stay with Anthropic) or the owner holds no own record of the family.
   The child goes only to another device than its parent's that announces the program's runtime and `capacity.move` (amendment of 2026-12-21 below); access, quota keys, the device state, the relay and the outside claims of production logs read its own combination before the task's pin, and a log query of the task is refused while such a reviewer runs.
   Any other profile, model or program takes the ordinary path, which refuses a model outside the task's pin: there is no general way across providers.
5. **Selection before the review runs.**
   Only where the central policy governs Review 2 of the base (a base of a repository it serves that names a `review2_model`):
   - the coordinator's Review 2 job names the model and the rights profile `review` (`agent_hub.coordinator.texts.review2_model`), and outside the coordinator the answer of `github.get_pull_request` names the model (`review2_model`), which the harness tells the session to start the reviewer with under that profile;
   - the profile writes nothing on GitHub, so the reviewer answers with the A38 record and the session posts it unchanged, and the platform checks its lanes against the reviewer's recorded model;
   - `review2_model` is null while the device does not know the hub's decision yet, and the session waits instead of choosing a model.

   Where no such rule applies the answer carries no `review2_model` and Review 2, Review 1 and every other review run exactly as before; the refusal `review_rule=review2_model` names the model as well.
6. **Truthful records.**
   A record names the model its review session ran with ([KONZEPT E-80](../KONZEPT.md#e-80)); `a38_models` checks every pass lane against the models the hub recorded for the task's subagent sessions, unchanged.
   It now knows the provider `OpenAI` for a model number starting with `gpt-` and the label `GPT-6.3 Astra` of `gpt-6.3-astra` (`PROGRAM_LABELS`, kept a subset of the hub's family table by a test).
7. **The family's list.**
   `gpt-6.3-astra` joins the family `openai` with its provider's documented context window of 1,050,000 tokens; the family's default stays `gpt-5.2-codex`, and listing grants no access.
8. **When the decision flips.**
   A Review 2 counts only for the model the judging release decided.
   A head whose Review 2 ran with `claude-fable-5-2` before a release accepted the program needs a Review 2 of the preferred model before its merge; the refusal names it, the one-review-per-head rule lets a Review 2 of another model through (ADR-1145), and no record is relabelled.
9. **No downgrade for anything else.**
   Only a program that is not accepted keeps the base's model.
   Once it is accepted, a review defect, a failed session, a missing record, a task that read production logs or no device with the program's runtime never selects the other model: the request is refused or waits with its reason, and the merge waits for a Review 2 of the preferred model.

## What remains before the preferred model applies

- The acceptance run of the pinned second program passes and records it in `images/atk-gate.json`, and the same change regenerates `src/agent_hub/agents/acceptance.json`.
- The release with that record reaches the hub and the devices, whose goldens then announce the program.
- The task owner holds an own record of the family that serves `gpt-6.3-astra`.

## Consequences

- While the program is not accepted, Review 2 into `develop` requires `claude-fable-5-2` exactly as before, and nothing else changes for `staging`, `main`, Review 1, task defaults or other repositories.
- The release that accepts the program makes every gate require `gpt-6.3-astra`, and the reviewer of a first-program task runs on the second program, without an operator step.
- A Review 2 of the wrong model, of mixed models or without a model never counts, and its refusal names the model to run.

## Amendment of 2026-12-21: the runner passes the reviewer request on to the hub

The runner's check of `subagent.request` (step 7) admitted only models of its packaged catalog, the first program's, so the request of decision 4 failed on the device with `model_not_allowed`.
The truth stays with the hub ([KONZEPT E-76](../KONZEPT.md#e-76), [ADR-820](820-a-device-decides-nothing.md)): a request with the profile `review` whose model that catalog does not list passes the runner with its syntax checked only; every other request keeps the catalog check.
The hub decides it in check H4b: the reviewer of decision 4 as before, a pinned task's refusals unchanged, and for a task without a pin (or with `multi_agent` off) a model its catalog does not offer is `rejected` `model_not_allowed`.

## Amendment of 2026-12-21: the reviewer never starts on its parent's device

Decision 4 placed the reviewer on any device that announces the program's runtime, the parent's device included.
The parent's runner starts a child it keeps before any device state lists it, from the registration answer, which names no program; so the reviewer ran the first program on its model and was refused (`model_not_served`).

- A child with its own combination never goes to its parent's device (`agent_hub.operations.placement.device_for`): not in the one order of rule E-92 ([ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)).
  It also does not stay there for a task whose children otherwise stay with their parent - a test workgroup (ADR-112) or a task that holds a dedicated Mac (ADR-325) - or for a parent whose runner takes no remote child.
- It goes only to another device that announces the program's runtime and `capacity.move`; that device's runner starts it from its device state entry, which names the program and the model.
- Without another device that runs the program, and for a task or parent of the first point, the `subagent.request` is denied with `model_not_allowed`; with another device that runs it but none that can take it now (no `capacity.move` or no room) it is denied with `workvm_unavailable`, and such a child never waits without a device.
  In either case no child exists; it never runs on the wrong program, and the merge waits for a Review 2 of the preferred model (decision 9).
- The rule is a deviation from rule E-92 (ADR-1774 section 1 points 2 and 3), recorded as gap (d) of V5 in [ADR-1774 section 5](1774-every-vm-is-self-contained-and-placed-independently.md#5-implementation-gaps-built-state-at-develop-0e570ae); the owner decides it.
  It can be lifted once the registration answer names the child's program under a feature the runner announces and the runner starts the child with it.

## Amendment of 2026-12-22: the runner judges no subagent's model

The runner's check of `subagent.request` (step 7) refused a model outside its packaged catalog for every profile but `review`, and any model of a session without a recorded access: a decision of the device that the hub already takes (rule E-76, [ADR-820](820-a-device-decides-nothing.md)).
The step is removed with what only it read (`CheckRequest.session` and `CheckRequest.catalog`); the runner checks the form of a `model_id` only, under every profile.
Check H4b refuses, for a task without a pin (or with `multi_agent` off), a model no access kind of the hub's catalog offers under every profile, `rejected` `model_not_allowed`, the code the runner gave before; a pinned task's refusals (`params_invalid`, `combination_unavailable`) and the reviewer of decision 4 are unchanged.
The refusal for a session without a recorded access has no counterpart: a session that registers operations runs on an access, and the child's access is the hub's order for the child's model ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 5), never the parent's.
The runner version does not rise ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): the runner carries out nothing new, and the hub decides every registration the same way, whichever runner sent it.
An older runner keeps its own check and refuses before the hub, which fails closed; a newer runner beside a hub before this amendment would accept an ordinary child of a task without a pin with a model outside the catalog, whose start then fails because no access serves the model: release the hub first or together with the runners.

## Amendment of 2026-12-21: the platform brings such a head to a new Review 2 (decision 8)

Decision 8 left the head of a finished task to the refusal at the merge, which only a session that asks for the merge sees.
A task that had finished its reviews was idle or ended, so its pull request stood open and nobody learnt why.

- The guard of open pull requests ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md), `agent_hub.openpulls.store.review2_due`) finds such a head itself, from the hub's stored rows only.
- A head is due when the merge gate refuses its own Review 2 with `review2_model`: the hub now decides the base's preferred model, and the Review 2 record the gate counts does not block the merge and names another model, read by the reader.
- The gate counts the newest valid Review 2 record of the pull request's author at the head (`hub.core_review`), as the guard selects the second run; an invalid record is skipped for an older valid one.
- The gate checks the model of a clearing record before its defects, so a record with defects that does not block (`blocks_merge` false, stored as `hub.core_review.blocks_merge`) is due as well.
- A head whose counted Review 2 names the decided model is never due, and one whose counted Review 2 blocks is the gate's `review2_defects`, fixed first.
- Review 1 is not read: such a head needs a new Review 2 whatever Review 1 says.
- Once per pull request and head, and at once, the guard tells the task's idle session with a notice, or starts a new main session of a closed or ended task, as for every unattended pull request.
- The notice names the model and asks for a new Review 2 of exactly this head with it (`agent_hub.notices.pull.text`).
- The order keeps that model (`hub.core_pull_order.review2_model`, hub migration `20261221221500_core_pull_order_review2`), which marks the once; the guard's hourly repeats name it too while the head stays so.
- The guard's job runs every minute and decides from stored rows, so the first pass after a release that changes the decision finds every pull request already in that state, and so does every later pass; no operator step and no command is needed.
- Its limits: a task in the working mode `coordinator` stays its hub's, a pull request that waits for a named person stays alone, and a record whose model (or, with defects, whose flag) the reader has not written yet is no ground.
- Amended by the ADR-1417 addendum "The hand-back": a task in the working mode `coordinator` that handed the pull request back counts as a task without the mode for it.
- Further limits, because the hub keeps no commits or changed files of a pull request: a Review 2 of an earlier head that the gate still counts over Markdown-only commits, and an `n_a` Review 2 of a Markdown-only pull request (decision 1, stored as `invalid`), are no ground; such a head is refused at the merge without this notice, and the guard's hourly notice still reaches its task.

## Amendment of 2026-12-21: the path tested end to end

This builds on the amendments "the runner passes the reviewer request on to the hub" and "the reviewer never starts on its parent's device".

- Found by reading, without a test: the program missing from the registration answer also reaches every subagent of a task pinned to the second program that starts on its parent's device, which starts without its program as well.
- The test `tests/platform/hub/models/test_review_2_second_program_path.py` runs one Review 2 from the session's request to the merge gates.
  It covers the runner's formal check, the hub's registration and the reviewer's own combination, the placement on another device that runs the program, and that device's state as the runner's parser reads it.
  It goes on with the hub's record of the model, the A38 record check and the decision of both merge gates; a second test denies the reviewer of a task that holds a dedicated Mac.
- It runs under the simulated released state of [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2: it forces `policy.gates_take_decision` True, which is False on develop while the minimum runner version is below the one that takes the decision, so the preferred model is not in effect today.
- The test sets the registration fields `child_model` and `child_profile` itself (the runner's `register.build` does not run), and it builds the order of the runner's model choice from the hub's row; `ordered.model_of` returns the program's model without reading that order, so the step proves that the program and the model reach the runner's parser, not a check of the ordered access.
- The device's start of the child (`agent_runner.subagents.remote`), the opening of the owner's record on the device (`agent_runner.model.ordered`) and the guest's start of the second program are not part of it.

## Amendment of 2026-12-22: the preferred model takes effect once the gates are central

This follows the owner's decision of 2026-12-21 that Review 2 of pull requests into `develop` names `gpt-6.3-astra` instead of `claude-fable-5-2`, and [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), amendment of 2026-12-22.

- The release accepts `codex-app-server`; once every device the hub gives gate work takes the hub's decision (`policy.gates_take_decision` with `policy.GATE_WORK_MINIMUM` at 7), the hub decides `gpt-6.3-astra` for `develop`.
  The hub's merge gates, the device state's `review2_models`, the coordinator, the answer of `github.get_pull_request` and the reviewer of the accepted program (decision 4) take it.
- `GATE_WORK_MINIMUM` is 6 until the change that adds the hub's refusals of gate work to a runner below 7 (check H3e and the `ready` order of auto-merge) raises it to 7 in the same change; until then the hub decides `claude-fable-5-2` as before.
- The hub's minimum runner version stays 6: a runner of version 6 keeps the base's own model in its code, but from then on the hub gives it no Ready and no merge to judge.
- Open pull requests whose counted Review 2 names `claude-fable-5-2` are brought to a new Review 2 of `gpt-6.3-astra` by the path of decision 8 (amendment "the platform brings such a head to a new Review 2"), once per pull request and head after the release.
- It takes effect only after the Ready rule has left the runner (#1939) and the refusals are wired into their real paths.
  `tests/platform/hub/automerge/rules/test_review2_gates_central.py`, a test of the light check `platform-pr-check`, pins the base's model while `GATE_WORK_MINIMUM` is below 7 and holds the strict half as soon as a change raises it to 7.
  The strict half turns the light check `check` red on that change until #1939 and its refusals are in; the hub's own merges need the light checks, and a person who merges it by hand keeps the order that pull request states.
- The test of the path tested end to end still forces `policy.gates_take_decision` True, the release's own value from then on, so the path does not depend on it.
