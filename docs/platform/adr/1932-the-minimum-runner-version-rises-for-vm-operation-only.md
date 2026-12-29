# ADR-1932: The minimum runner version rises for VM operation only

Status: Accepted (2026-12-21), the owner's rule of 2026-12-21 after a business rule raised the minimum runner version.
Amends [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md) section 1 and [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (the raise of the minimum to 7); builds on [ADR-538](538-a-runner-is-only-hardware.md) and [ADR-820](820-a-device-decides-nothing.md).
Amended on 2026-12-22 by pull request #1986: the hub's decision itself holds section 2, so an accepted program no longer fails the test; the preferred model applies only while the program is accepted and every device the hub gives work takes the decision (`agent_hub.automerge.rules.policy.gates_take_decision`).
Amended again on 2026-12-22 by pull request #2081 ("the gates are central" below): that condition holds once the hub gives gate work only to runners that take the decision (`policy.GATE_WORK_MINIMUM` at 7, raised together with the refusals of that gate work), with `MINIMUM` still 6.

- [KONZEPT](../KONZEPT.md): [E-89](../KONZEPT.md#e-89), [E-78](../KONZEPT.md#e-78), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The hub's minimum runner version is at most the runner version of its own release and rises only when a runner that ignores a new order would run, stop, size or connect a Lima VM wrong.
  A business rule never raises it: `runner_version.RAISES` names the reason and the kind (`vm` or `rule`) of every runner version, and a test refuses a minimum of the kind `rule`.
  The raise to 7 of ADR-1882 is withdrawn; the minimum is 6 again (ADR-1836, the cap of an ordinary work VM).

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-1882 let the runner's GitHub gates (the Ready rule, the review rule of a merge and of an auto-merge attempt) take the hub's Review 2 model of each base from the device state (`review2_models`) and raised `agent_hub.device.runner_version.MINIMUM` from 6 to 7, because a runner of version 6 ignores that field.
On 2026-12-21 production's hub went live with that release before the runners; from then on no new session of the DFX organization started, about 30 tasks waited `device_outdated`.
A business rule - which model Review 2 must name - thereby required a runner release.
The owner's words: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim vm laufen“.
That restates rule E-78 and ADR-538 ("a runner device is only hardware") and ADR-820 ("a device decides nothing").

## Decision

### 1. The minimum rises for VM operation only

`RUNNER_VERSION` still rises whenever the runner of a release carries out something an older one does not.
`MINIMUM` rises only for VM operation: a new order of running, stopping, sizing or connecting a Lima VM that an older runner would carry out wrong (example: `work_max_cpus`, ADR-1836).
`MINIMUM` is never above `RUNNER_VERSION` (test), so the two may differ.
`runner_version.RAISES` names the decision record, the kind and the reason of every runner version above 1; `tests/platform/hub/device/test_runner_minimum_vm_only.py` fails when a runner version has no entry and when the entry of `MINIMUM` is not of the kind `vm`.
Since the amendment of 2026-12-22 to [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md), `RAISES` holds the raises 2 to 11 and the frozen ones, every later raise is a raise file with its kind and reason, and the test fails when a frozen number has no entry.
Versions 2 to 5 were raised for rules before this decision; they are history that the minimum of 6 covers.

### 2. The raise to 7 is withdrawn

`MINIMUM` is 6 again; `RUNNER_VERSION` stays 7, so runners of version 7 keep reading `review2_models`.
This is safe: while `MINIMUM` is below 7 the hub decides for every base the base's own `review2_model`, also when the release's acceptance artifact (`src/agent_hub/agents/acceptance.json`) accepts the preferred model's program (`policy.gates_take_decision`, amendment of 2026-12-22), and a runner of version 6 takes that model from its own policy - both runner versions require the same model.
While `MINIMUM` is below 7 the same test fails when the hub's decision of a base differs from that base's `review2_model`: the preferred model takes effect only once the gates that read it no longer run on a runner.

### 3. The gates leave the runner

The runner-logic inventory had called the gates "decides no work"; they are recorded as items RG-01 (Ready rule), RG-02 (review rule and Review 2 model), RG-03 (light-check rule) and RG-04 (the re-check of an auto-merge attempt the hub ordered), verdict `moves`, package WP-29 ([runner-logic-inventory/additions-github-gates.md](../runner-logic-inventory/additions-github-gates.md)).
Their move to the hub is a later change; removing the runner's own copy is then a runner release that the minimum never has to follow.

## Consequences

- A hub release no longer holds back devices for a business rule; the release order of [platform-release.md §1.2](../runbooks/platform-release.md#12-a-release-that-raises-the-runner-version) applies only to a release that raises `MINIMUM`.
- Until the gates are central, the preferred Review 2 model of ADR-1882 cannot take effect: the hub names the base's `review2_model` while `MINIMUM` is below 7, whether or not its program is accepted.

## Amendment of 2026-12-21: no runner gate reads the Review 2 model (WP-29c)

The release's acceptance artifact accepts `codex-app-server`; since the amendment of 2026-12-22 (#1986) the hub still decides the base's `review2_model` for `develop` while `MINIMUM` stays 6 (`policy.gates_take_decision`), so the pin of section 2 holds.
The owner's rules stand: `MINIMUM` does not rise for it and the acceptance stays.
The gates leave the runner (section 3) step by step, and a guard keeps them from coming back.

1. The pre-check of `github.merge` judges no A38 reviews, no Review 2 model and no light checks any more (items RG-02 and RG-03): the hub's merge executor decides them alone from its kept facts of exactly the pinned head (ADR-1660, `agent_hub.mergepolicy.assess`).
   The auto-merge attempt's re-check (RG-04) goes with WP-29a and the Ready rule (RG-01) with WP-29b.
2. The pin of section 2 stays until those packages have removed the last gate from the runner.
   Beside it, `tests/platform/hub/device/test_runner_minimum_vm_only.py` fails when a module of `agent_runner` or `agent_guest` outside its allow-list imports the runner's review rule, light-check rule or Review 2 decision, or reads a Review 2 model key of the approval policy or the device state, and when an allowed module no longer does (the list only shrinks).
   The allow-list names two remaining readers that decide no merge and no Ready: the review facts the hub asks for of a merged pull request and the `review2_model` hint of `github.get_pull_request` ([additions-github-gates.md](../runner-logic-inventory/additions-github-gates.md), RG-02).
3. A runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), keeps its own code unchanged under this hub.
   Its merge pre-check, Ready rule and auto-merge re-check take the Review 2 model from its own policy (version 6: `claude-fable-5-2`) or from `review2_models` (version 7 before WP-29c), which is the same model while the pin of section 2 holds, and refuse with `review_rule=<code>` or `checks_rule=<code>`.
   The pre-check of `github.merge` on a runner of this release - also of version 7 - refuses no merge for reviews, a Review 2 model or light checks; the hub's executor refuses with its reason.
   Only the device's auto-merge attempt and the Ready rule still check them until #1938 (WP-29a, RG-04) and #1939 (WP-29b, RG-01) remove them.
   Amendment of 2026-12-22: #1938 removed the auto-merge attempt, and #2106 removed `agent_runner.github.checks_rule`, which then had no caller.
   Amendment of 2026-12-23: #1939 (WP-29b) removed the Ready rule, so no runner module of this release judges reviews, a Review 2 model or light checks; a runner of version 7 to 16 still runs its old rule with `review2_models`, and #2104 refuses gate work to a runner below 7 (amendment "The gates are central", point 3).
   `RUNNER_VERSION` stays 7 and no runner version is raised for this, and none needs to be.

## Amendment of 2026-12-22: the gates are central (pull request #2081)

The owner decided on 2026-12-21 that Review 2 of pull requests into `develop` names `gpt-6.3-astra` (ADR-1882) instead of `claude-fable-5-2`.
This amendment replaces the condition of section 2 that kept it from taking effect, and `MINIMUM` stays 6 (section 1).

1. `policy.gates_take_decision` is true when `MINIMUM` is at least `REVIEW2_MODELS_RUNNER` (7), or when the hub gives gate work only to runners from that version: `policy.GATE_WORK_MINIMUM` is at least 7.
   `GATE_WORK_MINIMUM` is a constant of the release and the lowest runner version the hub gives gate work, a Ready or a merge whose reviews a device would judge.
   It is a fact of the release, never of the database, so the decision changes only with a release, and the paths that follow it act once on the change (point 4).
   It was 6 in the first change of #2081, the true fact while a runner of version 6 still got gate work, so `gates_take_decision` stayed false and the hub still decided `claude-fable-5-2`.
   The second change (#2104) raised it to 7 after #1939 (WP-29b) was merged, and the two refusals of point 3 are part of that same change, so the hub decides `gpt-6.3-astra` for `develop`.
2. Every device the hub gives gate work takes the hub's decision.
   A runner from version 7 to 16 (before the raise file `ADR-1939.json`, which made version 17) still has its own Ready rule, and that rule takes `review2_models` from the device state; a runner of version 17 or later announces `ready.hub` and decides no Ready and no merge at all (WP-29b, [ADR-1939](1939-the-hub-decides-and-writes-ready.md)).
   A runner below `GATE_WORK_MINIMUM` gets no gate work: `github.merge` needs `merge_target` (check H3d), which a runner below 7 never names, the hub orders no device an auto-merge attempt (WP-29a), and the two paths of point 3 refuse it.
3. Two paths still hand a device gate work, and both refuse a runner below `GATE_WORK_MINIMUM` or of an unknown version, reading that constant at the call as their single source.
   Check H3e (`agent_hub.operations.readying.decide`) refuses a `github.update_pull_request` without `ready_target` from a device that did not announce `ready.hub` and whose runner is below it (`refuses_below_gate_work`) with `runner_outdated` (`RUNNER_OUTDATED`; a device that does not know that code reads `params_invalid`, `agent_hub.compat`).
   It reads the runner version with the device's features in the one statement the registration already makes (`agent_hub.device.features.features_and_version`, a probe of the primary key), so the request path gains no statement.
   A device that announced `ready.hub` keeps its own path whatever version it reports: without `ready_target` it is refused `params_invalid`, with one the hub decides Ready from its facts.
   Auto-merge (`agent_hub.automerge.store`) hands the `ready` order only to a runner from `GATE_WORK_MINIMUM` without `ready.hub` (`orders_ready`, in `_readied`, the one function that sets `ready_by_device`), and only where the hub cannot write the Ready itself.
   For a runner below it the head stays marked readied and `not_ready` with the reason `ready_writer_unavailable` is audited once per head, as for a runner with `ready.hub`; only a device that announced `ready.hub` is told it, because an older runner would word that tell as its own failed call with the merge account.
   Once the hub can write, the head without a hub Ready is wanted again (`readying.ORPHANED`) and the hub writes it itself.
   Auto-merge reads the device's features and runner version in one statement, once per report (`automerge.store._runner`).

   What happens to a runner still below 7 when the hub is released before it is updated:
   - every `github.update_pull_request` of its sessions is refused `runner_outdated`; the parameter `draft` is sealed, so the hub cannot tell a Ready from a change of a title or a text, and those are refused too;
   - it gets no `ready` order from auto-merge;
   - the hub writes the Ready itself where it has a writer of the coordinator role for the organization; otherwise a person marks the pull request ready;
   - its VM work goes on, because `MINIMUM` stays 6 (section 1): its sessions run, and only its gate work is refused;
   - the device must be updated to a runner of version 7 or later.
4. When a release flips the decision, the decision of the device state is decided anew, because its key holds `gates_take_decision` (`agent_hub.sessions.review2`).
   The reader counts the runs of each open pull request with a Review 2 under the new model once (`agent_hub.pulls.reader`), and the guard of open pull requests orders a new Review 2 of `gpt-6.3-astra` once per pull request and head whose counted Review 2 names `claude-fable-5-2` (`agent_hub.openpulls.store.review2_due`, ADR-1882 decision 8).
5. `tests/platform/hub/automerge/rules/test_review2_gates_central.py` is a test of the light check `platform-pr-check` (`tests/platform/light-consistency.json`), which runs on every pull request and on develop, and it holds the half that fits the release's `GATE_WORK_MINIMUM`.
   While the constant is below 7 it holds the pin: the hub decides the base's own `review2_model` for `develop`, which a runner of version 6 takes itself.
   With `GATE_WORK_MINIMUM` at 7 it holds the strict half: it fails while a runner gate is pending (`PENDING` of `test_runner_minimum_vm_only.py` is not empty, or the runner's Ready rule still reads a Review 2 model), while the hub does not decide `gpt-6.3-astra` for `develop`, and while either refusal of point 3 is not wired into its real path or does not answer by the constant.
   The wiring is read from the code: check H3e (`readying.decide`) calls `refuses_below_gate_work`, every function of `agent_hub.automerge.store` that hands the `ready` order to a device calls `orders_ready`, and both read `policy.GATE_WORK_MINIMUM`.
   The hub's own merges (`github.merge` and auto-merge) need the light checks on exactly the merged head (`CONTRIBUTING.md`, ADR-1153 decision 10), so the hub merges no head on which the strict half fails.
   The first version of the guard (#2081) held the strict half unconditionally; merged with the constant at 6, it turned the light check `check` of develop red, so the strict half applies only from the constant of 7 (#2105), which #2104 raised together with the refusals after #1939.
6. The evidence of the refusals is in tests of the real paths (`tests/platform/hub/operations/test_readying_register.py`, `tests/platform/hub/automerge/test_decision.py`).
   Check H3e answers `runner_outdated` to a runner of version 6 and to one of an unknown version, passes a runner of version 7 and 11, and leaves a device with `ready.hub` on its own path.
   Auto-merge sends a runner of version 6 or of an unknown version no `ready` order and audits `not_ready` once per head.
   The volume test of the Ready paths (`tests/platform/hub/operations/test_readying_volume.py`, ADR-1191) asserts in every test run that the changed statement probes `device_pkey` and that H3e and the route refuse such a runner.
   Its test marked `timing`, which no usual run takes (ADR-3753), asserts the statement and the refusal of H3e below 100 ms at a million rows, and measures and prints the refused route at the hub.
7. The pin of section 2 in `test_runner_minimum_vm_only.py` holds while `gates_take_decision` is false, instead of while `MINIMUM` is below 7.
   A runner of version 6 keeps its own code (amendment of 2026-12-21, point 3); since `GATE_WORK_MINIMUM` is 7 it no longer judges a Ready, so its own model decides nothing.

## Amendment of 2026-12-22: the hub decides a finished link without a device (pull request #2083)

[ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10 point 9 lets the hub decide auto-merge of a finished link itself, right after a facts build and in a short sweep, besides a device's report.
That decision gives no device gate work, so the two paths of point 3 of the amendment above stay the only ones and nothing here changes with `GATE_WORK_MINIMUM`.

1. The hub keeps its own decision only when it handed an attempt to its merge executor and nothing is left for a device - no `ready`, no start of the light checks, no notice (`agent_hub.automerge.hubdecide`); every other decision is rolled back and left to the device's next report, so the Ready of a draft and the refusal of `orders_ready` stay on the report's path until WP-29b (#1939).
2. The executor judges the reviews, the Review 2 model and the light checks of exactly the pinned head as for every other merge (amendment of 2026-12-21, point 1), so no runner decides anything on this path.
3. Order of the changes: #2083 adds no Ready to the hub, and #1939 moves the Ready; either may be merged first.
   Once #1939 is on develop, a draft's Ready the hub writes itself may follow the same decision, in a change of its own.
