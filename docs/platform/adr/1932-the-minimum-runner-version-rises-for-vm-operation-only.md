# ADR-1932: The minimum runner version rises for VM operation only

Status: Accepted (2026-12-21), the owner's rule of 2026-12-21 after a business rule raised the minimum runner version.
Amends [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md) section 1 and [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (the raise of the minimum to 7); builds on [ADR-538](538-a-runner-is-only-hardware.md) and [ADR-820](820-a-device-decides-nothing.md).
Amended on 2026-12-22 by pull request #1986: the hub's decision itself holds section 2, so an accepted program no longer fails the test; the preferred model applies only while the program is accepted and every device the hub gives work takes the decision (`agent_hub.automerge.rules.policy.gates_take_decision`).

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
   `RUNNER_VERSION` stays 7 and no runner version is raised for this, and none needs to be.
