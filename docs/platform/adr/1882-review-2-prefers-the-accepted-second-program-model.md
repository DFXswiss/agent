# ADR-1882: Review 2 prefers the second program's model once it is accepted, else the base's model

Status: Accepted (2026-12-21).
Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) (2026-12-21): the raise of the hub's minimum runner version to 7 is withdrawn; while the minimum is below 7, the preferred model takes effect only once the GitHub gates that read it no longer run on a runner.
Amended again by ADR-1932 (2026-12-21, WP-29c): the merge pre-check no longer reads it, and a runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), fails closed.
Amended on 2026-12-21 by the owner's decision on the subscription of the second program (section "Amendment of 2026-12-21: the organization's subscription"): decision 4 takes the organization's subscription of the family first, the task owner's own record after it.
Amended on 2026-12-22 (section "Amendment of 2026-12-22"): the runner judges no subagent's model; the hub's check H4b alone does.
Amended on 2026-12-23 by the owner's decision on the stored subscription of the second program (section "Amendment of 2026-12-23: held exactly like the first-program subscriptions"): the organization's record takes the one release and access rule of the organization's first-program subscriptions, at any time, and a person's own login of it moves to the organization without a new login.
Amended by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The hand-back": the guard's order of a Review 2 of another model reaches a task in the working mode `coordinator` for a pull request it handed back.
Amended on 2026-12-23 by the owner's decision on the fallback (section "Amendment of 2026-12-23: Review 2 falls back to the base's model"): it replaces decision 1 as far as it forbids the base's model once the preferred one is decided, and decision 9.
Amended a second time on 2026-12-23 by the owner's decision on a missing model (section "Amendment of 2026-12-23: a task that cannot start the preferred model"): for a pull request whose task cannot start the preferred model at all, the hub's one decision is the base's model before any reviewer is asked for.
Amended on 2026-12-23 on production logs (section "Amendment of 2026-12-23: production logs are no reason"): with [ADR-775](775-production-logs-through-the-hub.md) section 3 as amended that day, a task that has read production logs gets the reviewer of the second program like any task; the fallback reason `logs_read` is no longer decided.
Amended on 2026-12-24 by the owner's order on several subscriptions of the second program (section "Amendment of 2026-12-24: several subscriptions of the second program per organization"): an organization may hold several of them, treated like its first-program subscriptions; so far the store admits them, the hub chooses among them and its routes manage them by ID.
Amended on 2026-12-25 on the owner's order to manage them completely (section "Built: the transfer, the commands and the web"): the transfer, the commands of the agent tool and the web handle an organization's subscriptions of both programs alike.
Amended on 2026-12-26 (section "Built: a limit per program" point 7): the organization's list makes no signature check in its request; a record whose check is not made yet is named as such, and the hub makes the check right after the answer.
Amended on 2026-12-26 (section "Amendment of 2026-12-26: a reviewer waits for a device of its program"): devices that are closed for new sessions, offline or full are no reason to fall back; `no_device` means that no other device of the workgroup could ever start the reviewer.
Amended on 2026-12-27 (section "Built: a limit per program" point 5): a rotation in one request takes at most 1 MiB of ciphertext and at most 100 records; more of either comes in parts.
Amended on 2026-12-27 (section "Built: every list names the provider"): every list of subscriptions names the provider of each entry in the one field `provider`, and the agent tool and the web show it.
Amended on 2026-12-27 by the owner's decision that no subscription is a primary one (section "Amendment of 2026-12-27: every subscription is an equal record"): every record of the second program is measured by its ID, at once after its login.
Amended on 2026-12-27 by the owner's order to treat both programs the same (section "Amendment of 2026-12-27: both programs alike for a person"): a person holds, lends and may not double subscriptions of the second program by the rules of the first one.
Amended on 2026-12-27 by the owner's order to treat both kinds of subscription the same in every part (section "Built: one list and one shape"): one list, one shape and one set of routes by ID for both providers.
Amended a second time on 2026-12-27 by the owner's order that both programs' subscriptions are treated the same (section "Built: the need of every login"): a person's login reports what it needs like an organization's and like one of the first program.
Amended a third time on 2026-12-27 by the owner's order of equal rights (section "Amendment of 2026-12-27: one login for both programs"): every login command, option and flow of the first program exists for the second one, the automatic login and the own mailbox included.
Amended on 2026-12-28 by the owner's decision that no subscription is a primary one (section "Built: every subscription of a person takes a use (2026-12-28)"): the owner chooses the use of every own subscription, and the record stored first loses its mark with that choice.
Amended on 2026-12-28 by the same decision (section "Built: the clients name the own sessions in a use (2026-12-28)"): a use that names the person itself is the one for the own sessions, and no client shows it as an organization or loses it.
Amended on 2026-12-28 by the same decision (section "Built: the own sessions as a use (2026-12-28)"): any number of a person's records can serve the own sessions, beside the organizations and the pool.
Amended on 2026-12-28 by the same order (section "Amendment of 2026-12-28: one account, one record for both programs"): the check after a login and the marks of a second login of one account hold for both programs.
Amended on 2026-12-27 (section "Amendment of 2026-12-27: Review 2 of a task of the second program"): such a task's reviewer runs the model it names and falls back to the base's model for the same reasons.
Amended by [ADR-4487](4487-review-1-runs-the-implementers-agent-program.md) (2026-12-30): a review subagent that names no model is a Review 1 and runs the implementer's agent program; Review 2 stays as decided here.
Amended on 2026-12-29 by the owner's order that no difference between the kinds remains: the primary record of the first program is logged in, changed and moved by the rules of the second one's.
The sections are "The platform logs every primary record in again (2026-12-29)", "The primary record of the first program is one like the second's (2026-12-29)" and "The login of the own sessions moves for both programs (2026-12-29)".
Amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 3 (the model of Review 2) and, for one narrow case, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6 (the pin of a task's sessions);
its amendment of 2026-12-21 also amends ADR-1027's amendment of 2026-12-14 point 2, the amendment of 2026-12-14 of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) and section 1 of [ADR-1892](1892-subscriptions-owned-by-an-organization.md);
builds on [ADR-021](021-single-agent-software-v1.md) (the attack-suite gate) and keeps [ADR-775](775-production-logs-through-the-hub.md) section 3 (as amended on 2026-12-23: the second program's family is a permitted provider family).
Amended a second time on 2026-12-29 by the same order (section "Amendment of 2026-12-29: both programs alike where work starts"): a reviewer of either program may start on its parent's device, a task the hub chose a program for without any access goes on with a login of either kind, and a logout by ID continues no task.
It ends the deviation from [E-78](../KONZEPT.md#e-78) point 6 (ADR-2020 D-2020-14) that the amendment of 2026-12-21 below ("the reviewer never starts on its parent's device") stated; that amendment holds no longer.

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
   The child's access is the subscription of the program's family that the task's organization holds (amendment of 2026-12-21 below), else the task owner's own record of the family - the subscription where there is one, else the API key -, opened like that of any session of the program; no credential is copied.
   The hub refuses such a request with `combination_unavailable`, never with another model, when the task has read production logs (ADR-775 section 3 before its amendment of 2026-12-23; no reason since then) or neither the organization nor the owner holds a record of the family.
   The child goes to a device that announces the program's runtime: another one with `capacity.move`, or its parent's with `child.program` (second amendment of 2026-12-29 below; until then only to another device);
   access, quota keys, the device state, the relay and the outside claims of production logs read its own combination before the task's pin, and a log query of the task is admitted while such a reviewer runs on its own access of the permitted family (amendment "production logs are no reason" below; before it, such a query was refused).
   Any other profile, model or program takes the ordinary path, which refuses a model outside the task's pin: there is no general way across providers.
5. **Selection before the review runs.**
   Only where the central policy governs Review 2 of the base (a base of a repository it serves that names a `review2_model`):
   - the coordinator's Review 2 job names the model and the rights profile `review` (`agent_hub.coordinator.texts.review2_model`), and outside the coordinator the answer of `github.get_pull_request` names the model (`review2_model`), which the harness tells the session to start the reviewer with under that profile;
   - the profile writes nothing on GitHub, so the reviewer answers with the A38 record and the session posts it unchanged, and the platform checks its lanes against the reviewer's recorded model;
   - `review2_model` is null while the device does not know the hub's decision yet, and the session waits instead of choosing a model.

   Where no such rule applies the answer carries no `review2_model` and Review 2, Review 1 and every other review run exactly as before; the refusal `review_rule=review2_model` names the model as well.
6. **Truthful records.**
   A record names the model its review session ran with ([KONZEPT E-80](../KONZEPT.md#e-80)); `a38_models` checks every pass lane against the models the hub recorded for the task's subagent sessions, unchanged.
   It now knows the provider `OpenAI` for a model number starting with `gpt-` and the label `GPT-6.3 Astra` of `gpt-6.3-astra` (the label of the model catalog, which names every model of the hub's family table; a test checks it).
7. **The family's list.**
   `gpt-6.3-astra` joins the family `openai` with its provider's documented context window of 1,050,000 tokens; the family's default stays `gpt-5.2-codex`, and listing grants no access.
8. **When the decision flips.**
   A Review 2 counts only for the model the judging release decided.
   A head whose Review 2 ran with `claude-fable-5-2` before a release accepted the program needs a Review 2 of the preferred model before its merge; the refusal names it, the one-review-per-head rule lets a Review 2 of another model through (ADR-1145), and no record is relabelled.
9. **No downgrade for anything else.**
   Replaced by the amendment of 2026-12-23 below.
   Only a program that is not accepted keeps the base's model.
   Once it is accepted, a review defect, a failed session, a missing record, a task that read production logs or no device with the program's runtime never selects the other model: the request is refused or waits with its reason, and the merge waits for a Review 2 of the preferred model.

## Amendment of 2026-12-23: production logs are no reason

### Rule

The first and the second agent program's provider families are treated alike, also for Review 2 after a task read
production logs.
Before, [ADR-775](775-production-logs-through-the-hub.md) section 3 kept such tasks with the first program's family,
so their reviewer fell back to the base's model (reason `logs_read`).
ADR-775 section 3 is amended the same day: the second program's family `openai` is a permitted provider
family like `claude` (`agent_hub.agents.combinations.LOG_PROVIDERS`).

### Decision

1. A task that has read production logs gets the reviewer of the second program exactly like any task: its own
   combination, its access (the organization's subscription of the family, else the owner's own record) and its
   next attempt after a refusal for lack of capacity (`agent_hub.agents.review_child.decide`,
   `agent_hub.sessions.child_retry.planned`).
   The checks `review_child.LOGS_READ` and `child_retry._logs_read` are
   removed: every family a preferred Review 2 model may name (`review_child.FAMILY_OF`) and the only family
   `hub.session_combination` admits are permitted.
   `tests/platform/test_log_providers.py::test_every_preferred_review_2_program_has_a_permitted_family` fails when a
   preferred program (`PREFERRED_PROGRAMS` of the hub's and the runner's approval policy) is not a key of
   `review_child.FAMILY_OF` or its family is outside `combinations.LOG_PROVIDERS`.
2. The fallback reason `logs_read` is no longer decided (`review2_fallback.DECIDED`).
   It stays in
   `review2_fallback.REASONS`, in the closed list of `hub.review2_fallback.reason` (migration
   `20261223105019_review2_fallback`, unchanged) and in the enum of `review2_fallbacks` of the device state, so the rows
   kept before this amendment are read and named as before and no older runner meets an unknown value.
   No migration and
   no contract change.
3. Every other reason falls back as before: `credential`, `quota`, `start_failed`, `no_device`.
   In both directions the rule is: a task that has read production logs gets the reviewer of the second program and
   its access, and a log query of the task is admitted while such a reviewer runs on its own access of the permitted
   family.
   This supersedes every earlier sentence of this ADR that says otherwise (decision 4, and the sentence naming
   `review_child.LOGS_READ` in the amendment "held exactly like the first-program subscriptions", left as written).
4. The reviewer has no scope of its own any more: `review_child.SCOPE` and `review_child.out_of_scope` (check H4 of
   `agent_hub.operations.register`) are removed, so the reviewer of the second program is bounded by its `review`
   rights profile exactly like a first-program review subagent - an operation the profile allows is admitted for both,
   one it refuses is refused for both.
   The rule above leaves no rule-only difference between the two reviewers; 03-api.md section 4 no longer says the
   child "registers only its review scope".
5. An older runner still refuses the second program's order for such a task (`access_refused` `logs_read`); the
   reviewer then fails before it works, and the parent's next request falls back with `start_failed` - the older side
   keeps the stricter rule until it is updated.

## Amendment of 2026-12-26: a reviewer waits for a device of its program

### Defect

- A runner rollout closes devices for new sessions for some minutes.
  The hub counts a closed device as offline, and the placement answered "no device now" for the reviewer, so the request fell back with `no_device` in the same second.
- In a rollout the reviewer waited all the same, because the base's model runs on the same devices and on the parent's own one, which the rollout closes too: a pause of minutes changed the model of the review and saved no time.
- In ten hours of 2026-12-26 with several rollouts the hub kept 114 fallbacks `no_device`, although the subscription of the second program was usable the whole day.

### Decision

1. **`no_device` means that no device of the workgroup could ever start the reviewer.**
   A device could when it is active and assigned, announces the program's runtime, `capacity.move` and what the reviewer's access needs, opens that access (`Combination.devices`), and passes the scheduler's conditions that do not depend on the moment (`agent_hub.scheduler.load.other_structural`, asked by `agent_hub.operations.placement.other_mover`).
   Since the second amendment of 2026-12-29 the parent's device counts as well once its runner takes a child placed later (`agent_hub.operations.placement.waits_beside`).
   A reviewer that already waits may be placed there once that runner announced `subagent.beside` ([ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)): it starts the child from its entry of the device state, which names its program.
2. **Closed for new sessions, offline, updating and full are states of the moment and no reason to fall back.**
   While such a device exists, the reviewer keeps the preferred model and its own combination and waits without a device like every other subagent; the sweep places it on a device of its program.
   At a bound on waiting children the request is denied `limit_exceeded`, as for every subagent; it does not fall back.
3. **The same holds for the next attempt of a refused reviewer** (`agent_hub.sessions.child_retry.startable`, with `subagent.retry` in place of `capacity.move`), also for one held by the limit of refusals in a row.
   An attempt whose access is not usable any more still falls back at once with `quota` or `credential`.
4. **A reviewer a device had no room for is no `start_failed`.**
   Its failure `capacity_exhausted` says something about the device and nothing about the program or the model (`review2_fallback.START_FAILED_SQL`).
   The same holds for a start the hub ended `stalled` because the device gave it no VM ([ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)).
5. **The wait has no bound of its own.**
   A first child that waits ends after 12 hours (`child_retry.OVERDUE`), before the parent's runner drops the request, and an attempt waits by the rules of every attempt.
   A shorter bound for reviewers would let a long rollout decide the model again.
   Where only a device without the preferred model's program has room, the base's model could start at once and the preferred one waits; that wait is accepted, because room is a state of the moment as well.
6. With the hub switch `child_anywhere` off no first child waits at all, so there a reviewer without a device now still falls back.

### Not covered

- The last device that announces the program's runtime stops announcing it while a reviewer already waits: a waiting first child keeps its model until it ends as overdue, and the next request falls back with `no_device`.
  A waiting attempt has no such end, as every attempt: it waits until a device takes it or its parent ends.
- A device that stays offline for days but remains active and assigned still counts as one that could start the reviewer, as it does for every other session; retiring it or ending its assignment ends that.
- An access that is used up while the reviewer waits is judged when it is placed, as for every waiting session.

## Amendment of 2026-12-23: Review 2 falls back to the base's model

### Owner decision (verbatim)

"wenn astra nicht verfügbar, egal welcher grund, dann auf fable zurückfallen, zum beispiel wenn zu wenig freies abo kontingent, dann fable"

### Defect

- Since the release that made the preferred model take effect, the hub decided `gpt-6.3-astra` for every pull request into `develop`, whether or not a reviewer of it could start for the pull request's task.
- The reviewer request was refused with `combination_unavailable` for a task that had read production logs or whose organization and owner held no record of the family, and a reviewer that no device could take was denied.
- A Review 2 of `claude-fable-5-2` was refused by every gate (`review_rule=review2_model`), so such a pull request could get no Review 2 that counts, and nothing merged (decision 9).

### Decision

1. **Whenever the preferred model cannot be used for a task, Review 2 runs with the base's `review2_model`, and that Review 2 counts.**
   This replaces decision 1 as far as it forbids the base's model once the preferred one is decided, and decision 9, including its sentence that after acceptance nothing "selects the other model".
   The preferred model stays preferred: every reviewer request is decided again, and the reviewer runs the preferred model whenever none of the reasons below holds.
2. **The reasons.**
   The hub checks them at every `subagent.request` of a review subagent for the preferred model, in this order (`agent_hub.agents.review2_fallback.REASONS`):
   - `logs_read`: the task has read production logs - no longer decided since the amendment "production logs are no reason" of 2026-12-23 above; the value stays readable for the rows that name it;
   - `credential`: neither the task's organization nor the task owner holds a record of the program's family;
   - `quota`: every subscription of the family the access walk would take (`agent_hub.models.access.walk`: the owner's own, then the organization's where the crossing rules allow it, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 2) is used up by the access decision's own rule, and the owner holds no API key of the family;
   - used up means a limit the hub keeps of the subscription (used up, refused by its provider, or refusing the preferred model) or its newest reading; a free own subscription or an API key keeps the preferred model;
   - a record the reviewer's session cannot open when it starts (the organization's without a relay that serves it) is the access decision's to judge: a reviewer that gets no access before it works fails (`model_quota_exhausted`), and the parent's next request falls back with `start_failed`;
   - `start_failed`: a reviewer of the program for the task failed before it worked, within the hub's existing window of sessions that failed before they worked (`agent_hub.scheduler.health.START_WINDOW_SECONDS`, 30 minutes, reused), for another reason than a device without room (amendment of 2026-12-26 above);
   - `no_device`: no device of the workgroup could ever start the reviewer (amendment of 2026-12-26 above; until then: no device took it at that moment), decided before the registration's checks judge the request;
   - `no_device` as well for the next attempt of a reviewer a device refused for lack of capacity, when no device could ever start that attempt (`agent_hub.sessions.child_retry.start`): the attempt is an ordinary child of the task on the base's model;
   - since the amendment of 2026-12-24 below that attempt falls back with `quota` or `credential` when its access is not usable any more at that moment.
3. **The hub decides, the device carries it out** ([ADR-820](820-a-device-decides-nothing.md)).
   On a fallback the registration starts the reviewer on the base's `review2_model` under the task's own pin, as an ordinary child of the task (`agent_hub.operations.register`, `_review_fallback` and `_child_placement`); its answer names that model (`child_model`), which the parent's runner starts the child with.
   The answer's model wins over the request's `model_id` at the start, at a resume, when a stalled start is set up again and when the child's gateway takes a new order; a child placed on another device takes the required model its entry lists ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 5, amendment of 2026-12-23).
   A runner before that fix let the request's preferred model win, and its own check refused every order of the fallback (`model_not_served`), so the reviewer failed `model_access_unavailable`; the fix raises `RUNNER_VERSION` by the raise file `runner_raises/PR-2324.json` of the kind `rule`.
   A parent device that has not announced `model.access_order` would start the child on the requested model, so there the request is refused `combination_unavailable` as before.
   The session asks for the preferred model as before; it does not choose the fallback itself.
4. **The record.**
   Each fallback is a row of `hub.review2_fallback` (migration `20261223105019_review2_fallback`): the task, the program and the preferred model, the model the reviewer ran on, the reason and the `subagent.request`; a row is never changed or removed (E-66).
   The device state names the newest fallback of each task of its sessions (`review2_fallbacks`, `GET /v1/device/state`, contract `device-state.response.json`).
   The review record names the model the reviewer ran with, as every record does ([KONZEPT E-80](../KONZEPT.md#e-80)); the reason is the row of the task.
5. **Every gate counts it.**
   For a pull request one of whose tasks has a fallback (`review2_fallback.for_pulls` over `hub.core_pull_task`), a Review 2 whose pass lanes all name the base's `review2_model` counts beside one of the preferred model; lanes of the two mixed never count.
   That holds for:
   - the merge executor's, auto-merge's and the Ready rule's facts (`agent_hub.automerge.hubfacts.build` with `fell_back`, `rules.guard.guarded`);
   - the hub's pull request rows (`agent_hub.pulls.store.counted_review`);
   - the coordinator (`coordinator.store.reviews_of`, `carry`, `writes.record_review`);
   - the guard of open pull requests (`openpulls.store.review2_due`);
   - the merge obligations: the hub names the model in its answer to `POST /v1/device/pr-outcomes` (`review2_fallback`), and the runner's facts of a merged link count it (`agent_runner.contexts.obligations`, `review_rule.Requirement.fallback`).
6. **Runner version.**
   An older runner reads past `review2_fallback` and would report such a Review 2 as one of another model, so this amendment raises `RUNNER_VERSION` by the raise file `runner_raises/PR-2218.json` of the kind `rule`; the hub's `MINIMUM` stays.
   Release the hub first or together with the runners: a runner of this change beside an older hub gets no `review2_fallback` and reads as before.

### What stays

- ADR-775 section 3: a task that read production logs gets no session of the second program; it now gets its Review 2 from the base's model.
  Superseded by the amendment "production logs are no reason" of 2026-12-23: such a task gets the reviewer of the second program like any task.
- The base's `review2_model` decision of a base whose program is not accepted, and every base without a preferred model, are unchanged.
- A pull request none of whose tasks has a fallback still needs a Review 2 of the preferred model once it is decided, and decision 8 still brings such a head to a new Review 2.

### Not covered

- A reviewer that started on the preferred model and fails during its review is no `start_failed` (it worked); its parent asks again, and the next request is decided anew.
- The fallback of a pull request is read from its task links: a task that reviews another task's pull request and fell back lets a Review 2 of the base's model count for that pull request.

## Amendment of 2026-12-23: a task that cannot start the preferred model

### Owner decision (verbatim)

"den Hub auf Fable zurückfallen lassen, wenn das Modell fehlt"

### Defect

- The amendment above decides a fallback only when a reviewer of the preferred model is asked for, and its gates count the base's model only after such a request was recorded.
- Until then the hub named `gpt-6.3-astra` for every pull request into `develop`: in `github.get_pull_request` (`review2_model`), in the device state and in the coordinator's `review_2` job.
- The DFX organization holds no record of the program's family, and no owner of its tasks holds one (`agent-platform models` names `gpt-6.3-astra` `available: false` on every access), so a session of such a task was told to request a reviewer that cannot start.
- When the request was not decided as a fallback (an older hub, an older parent runner, a refused start), the pull request had no Review 2 that counts: agent#2204 failed three times on 2026-12-23 (`combination_unavailable`, `agent_start_failed`, `model_access_unavailable`).

### Decision

1. **The hub decides per pull request before any reviewer is asked for.**
   While the preferred model is in effect (`policy.in_effect`), a task none of whose accesses can start it has the base's `review2_model` as the hub's one Review 2 decision for its pull requests.
   Such a task is one whose organization holds no record of the program family's subscription and whose owner holds no own record of the family: the reason `credential` of the reviewer's access walk (`agent_hub.agents.review_child.record_kinds`).
   An organization that holds further records alone counts as one without a record while none of its devices opens them (amendment of 2026-12-24 below, `review2_fallback._unstartable`).
   An owner who holds no marked record but uses a further one for the own sessions counts as one with a record once a device of the organization takes it (amendment of 2026-12-28 below).
   It is read live from the records (`agent_hub.agents.review2_fallback.NO_ACCESS`) and kept nowhere: the moment the organization or the owner holds such a record, the preferred model applies again without a change of code.
2. **Every gate counts it.**
   `review2_fallback.models_of_pulls`, `for_pulls` and `for_pull`, which every gate of the amendment above reads, name the base's model for a pull request one of whose tasks cannot start the preferred model, beside the recorded fallbacks; so do the merge obligations for a link without a core pull request (`review2_fallback.models_of_tasks`).
3. **Every reader names it.**
   - The device state names such tasks of the device's sessions with the model (`review2_task_models`: task to `{preferred: model}`, `review2_fallback.task_models`).
   - `github.get_pull_request` of a session of such a task names the base's model as `review2_model` (`agent_runner.github.review2_decision.for_task`).
     An older runner reads past the field and names the preferred model, so this amendment raises `RUNNER_VERSION` by the raise file `runner_raises/PR-2340.json` of the kind `rule`.
     The hub's `MINIMUM` stays: the registration still starts the reviewer on the base's model with the reason `credential` as in the amendment above, and the gates count it.
   - The coordinator's `review_2` job names the base's model for such a pull request (`coordinator.store.unstartable_model`, `Order.review2`).
4. **The base's decision is unchanged.**
   `policy.decide` and `review2_models` stay the decision of a base, and a pull request whose tasks can all start the preferred model still needs a Review 2 of it, also when a reviewer of it fails later (the amendment above decides that case at the request).

### Not covered

- `github.get_pull_request` names the decision of the session's own task; a session that reviews a pull request of another task gets the decision of its own task, while the gates read the pull request's tasks.
- A task pinned to the second program, or a hub whose switch `multi_agent` is off, is judged by the records alone.

## Amendment of 2026-12-21: the organization's subscription

### Defect

- Decision 4 gave the reviewer only the task owner's own record of the family (`agent_hub.agents.review_child.decide`, the loop over `access.has_record` of the owner; the access decision read only the owner's own record, and the runner's `_program_own` takes only the source `own`).
- Only one person holds such a record, so the Review 2 of every other owner's pull request into `develop` was refused with `combination_unavailable`, and no such pull request could merge.
- Before the hub was even asked, the runner's check of `subagent.request` (`agent_runner.operations.checks.check`) refused every `model_id` outside the first program's packaged catalog with `model_not_allowed`, so the reviewer of decision 4 was unreachable on every device.

### Owner decision (verbatim)

"gpt abo muss in der dfx orga sein, analog den 77 claude abps"

The subscription of the second program is held by the organization exactly like its first-program subscriptions ([ADR-1892](1892-subscriptions-owned-by-an-organization.md)), not as a person's own login.
Those are served under [KONZEPT E-95](../KONZEPT.md#e-95) of 2026-12-21 (ADR-1892 section 6 "Amended 2026-12-21", KM-35 as amended): among devices only central executors read an organization's credential key `OCK`, measure and renew its subscriptions, and a session gets one of them through the relay of a central executor that holds `OCK`, never on its own device.
This amendment follows that rule for the organization's record of the second program; it widens no deviation of E-95.

### Decision

1. **The record.**
   An organization holds at most one `openai_subscription` record, its primary record of the kind (`records.ORG_PRIMARY_KINDS`), sealed under its credential key `OCK` like its first-program subscriptions; the migration `20261221215857_org_program_subscription` widens `credential_org_check` for it, and the unique index `credential_owner_primary` keeps it to one.
   One record per organization, not a list: the body is the program's device-code login, and the organization needs one login of the family; a further subscription of the family would need the use mirror and the pool of ADR-788, which the family does not have.
   Superseded by the amendment of 2026-12-24 below: an organization may hold several, and neither the use mirror nor the pool is needed for it.
2. **Login.**
   An admin of the organization runs `agent-platform program login --org <org_id>`.
   The request `program.login` names the organization (`owner` in the sealed body, `org_id` in plaintext, `ORG_SUBSCRIPTION_KINDS` behind the switch `org_subscriptions`) and goes only to a valid central executor that holds `OCK` (E-95; `agent_hub.requests.store.ORG_CENTRAL_KINDS`, `org_device`; `GET /v1/me/devices?purpose=program_login&org=` lists only those).
   That executor stores the login with `PUT /v1/device/credentials/{org}/openai_subscription` answering the request (`writes_for`), sealed under the current epoch of `OCK`; the hub takes that write, and the read of the record (`GET /v1/device/credentials/{org}/openai_subscription`), from a valid central executor only.
   Renewal and quota reading are those of ADR-1892 section 6 as amended: the elected central executor renews it without a request (`renewal: true`; the hub refuses the renewal write of any other device) and reports its windows under the record.
3. **Use by every session of the organization.**
   A session pinned to the second program's family - the Review 2 reviewer of decision 4 and every session of a task pinned to the program - takes the record of the task's organization in the walk of both programs (`access.candidates`).
   Amended on 2026-12-27: the owner's own record comes first and the crossing rules apply, as for the first program ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 2, "one walk for both agent programs"); the two sentences on the order below no longer hold.
   The record is released to the session by the rule of ADR-1892 section 6 as amended (E-95, `access.org_relayed`): the session's device takes the relay form (`relay.runs_relay`) and a central executor that serves the relay online holds the current epoch of `OCK`; the session's own device holding `OCK` releases nothing.
   The release of the organization's first-program subscriptions still reads the session's device until gate 3 of central-executor.md section 13.1 is built; this record, new with this amendment, takes the amended rule at once.
   It takes the task owner's own record of the same family and model only when the organization holds none, no such relay serves the session, or the organization's record is used up or refused.
   Amended by [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md), behind the switch `admin_private_accesses`.
   There a session of an admin's private organization takes, after its own organization's record and before its owner's own, the record of each organization its owner is an active admin of in which its device acts, the first free one, each released by the same rule.
   Amended on 2026-12-27: those records stand in one ranking with the organization's own, not in the order of the organizations.
   The fallback is no downgrade in the sense of decision 9: the model and the family stay, only the record changes, as a first-program session moves between its owner's own subscription and the organization's (ADR-818).
   The order is the organization's subscription (`source` `shared` with the record's ID), so the limits a session observes on it are kept under the record's ID (`limits.ACCESS_KEY`) and the marks of its reading under the organization's family key (`limits.own_key` with the organization).
   A reading of the organization's family key is applied to the record's key as well (`models.outbox.quota_read`): it ends a block of the record's current version and decides again for the record's sessions, as for every record of the organization.
   Such a session is held by urgency like one of the first program, by the figure of the second program's subscriptions of the organization ([ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md), amendment of 2026-12-27).
   Its row of the decision log names the source `shared` and the record's ID in `chosen`, so it is a moment the organization's subscriptions served (`notifications.rules._SERVED`, the partial index `access_decision_served`) and ends an outage, which counts the subscriptions of both programs ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 6).
   A record the runner of the session's device refused is a candidate of the decision log with the reason `runner_refused`, also when it is the organization's only one.
   One that is also blocked or used up is logged and treated as that and counts for no device, as for the first program (`agent_hub.models.access.candidates`).
   With nothing else a main session waits for a used-up record, and for one that is blocked or refused by the runner it gets only the time to look again (`limits.PROBE`) and fails at its start with `model_access_unavailable`, as for the first program.
   The start counts for that device only when the session never worked and failed with `model_access_unavailable` or `combination_unavailable`, its newest decision there named no access and held no eligible subscription, and the refusal was `missing`, `unreadable` or `record_invalid` (`agent_hub.scheduler.health.DEVICE_ACCESS`).
   The hub's next attempt, which only the newest main session of a task gets (ADR-371), avoids the device while another one is eligible.
   A subagent without another access gets a wait with `model_quota_exhausted`: that start does not count and gets no next attempt; only when its runner gives up at the third refused order does it fail with `model_access_unavailable`, which counts under the same conditions.
4. **The runner and the central executor.**
   Only the relay form (05-runner.md section 10.2a) carries such an order out: the session's runner opens nothing and provisions the relay form with the label `subscription` (`model.ordered._relay`, `label_of`),
   and the central executor opens the record like the organization's first-program subscriptions (`relay.resolver.ExecutorResolver._organization`): only while it holds `OCK` and only with exactly the ordered ID, else `unreadable`, never another record and never the owner's own.
   The hub keeps the executor's refusal of the order (`unreadable`, or `order_invalid` of an older executor) under the record's ID with the executor as the device (`models.outbox.access_refused`).
   The decision counts a refusal by an executor that serves the relay (`access.org_relayed`) like one by the session's own device (`limits.refused_by` over both, no further statement): the record is not usable for the sessions it serves until the refusal ends, and the owner's own record serves them (decision 3).
   No runner device opens it: the direct path refuses an order `shared` of a further family with `order_invalid` (`model.ordered._program_own`, `model.gateways._ordered_entry`), and the session takes the hub's next order.
   Only a central executor re-reads the record on the organization's change notice (`credentials.identities.refresh` with `cache.ORG_KINDS`; a `404` purges it); every other device of the organization asks nothing for it.
   So the hub writes the change notice of this record (`hub.credential_notice`) and sends its hint `credentials {org}` only to the valid central executors among the holders of the organization's key (`central.store.executors` intersected with `holder_ids`, `credentials.notices.note_change` with `central_kinds`).
   That holds at a login and a renewal (`records.put_record` with `owner_kind` `org`) and at a rotation of the organization's key (`subscriptions.orgowned.rotate_org`, for this kind); the organization's other records are noticed to every holder as before.
   Any other holder could never clear such a notice (only a central executor reads the record) and would keep the organization in `credentials_changed` of `GET /v1/device/state`, so it would run `identities.refresh` and `subscriptions.sync_owner` at every reconcile.
   The check adds two short reads to those writes only: the newest certificates (`central.store.EXECUTORS`) and the head of the platform log, whose verified state is the kept one (`orgs.logs.platform_state`).
   A central executor of the runner version before this amendment answers the order `shared` of such a session `order_invalid` and ends a `program.login` naming `owner`, so this amendment raises `RUNNER_VERSION` by one raise file of the kind `rule` (E-89).
   It is `runner_raises/PR-1979.json` of both packages, and its number follows from the merge order ([ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md), amendment of 2026-12-22).
   The hub's `MINIMUM` stays 6 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)), so an older runner keeps its work and refuses only those two forms (`contracts/changes/org-program-subscription.md`).
5. **The same list and the rotation.**
   `GET /v1/orgs/{org}/subscriptions` carries the organization's record as `program_records` (one statement, at most one row), which `agent-platform subscriptions org` shows and `agent-platform subscriptions org-rotate` seals again with the organization's other records.
   *Amended 2026-12-27 (section "Built: one list and one shape"): the clients read it in the one list; `program_records` stays for older ones.*
6. **The device's check of the request.**
   The runner lets the reviewer request of decision 4 through as the amendment of 2026-12-22 "the runner judges no subagent's model" below says.
   A `subagent.request` passes the runner with the form of its `model_id` checked only, under every profile, and the hub decides it in check H4b ([ADR-820](820-a-device-decides-nothing.md)); the device reads no Review 2 model for it.
   The first program's catalog gets no model of the second program.
7. **What stays.**
   No credential is copied to a session; the central executor opens the sealed record and injects it at the relay.
   ADR-775 section 3 held unchanged then: a task that had read production logs got no reviewer and no session of the family, whichever record existed (superseded on 2026-12-23, amendment "production logs are no reason").
   The placement of the reviewer is unchanged: its candidates are the devices of the task's workgroup; none of them needs `OCK` (E-95), because the record reaches the reviewer only through the relay.
   While no relay of a central executor with `OCK` serves the session the organization's record is not usable until the next look (`RECHECK`): the session takes the owner's own record, else it gets the wait of an access that is not usable now (a reviewer that has not started fails with `model_quota_exhausted`, and its parent asks again).

### The existing own login

- The own login of the task owner stays until the organization's works; nothing deletes it.
- The organization's subscription is a new login (`agent-platform program login --org <org_id>`), not a move of the own record: a moved record would leave no fallback, and two copies of one login would share one refresh token, which the provider rotates with every renewal, so one copy would die at the other's renewal.
- Once a Review 2 has run on the organization's subscription (its order `shared`), the owner may remove the own login with `agent-platform credentials delete --kind openai_subscription`.

### Not covered

- A deleted organization record is withdrawn from a running session by the hub's next order, not by the runner's purge listener, which names the owner's sessions only.
- There is no logout or removal route of the organization's record yet; a new login over it replaces the login.

## Amendment of 2026-12-23: held exactly like the first-program subscriptions

### Defect

- Since the release of 2026-12-23 the hub decides `gpt-6.3-astra` for Review 2 into `develop`, and the reviewer of decision 4 was refused `combination_unavailable` for every task whose owner holds no own record of the family (DFXswiss/intern#787).
- The organization's record of the amendment of 2026-12-21 could not help: it was released only through the relay of a central executor (section "Decision" point 3 of that amendment, `access.org_relayed`), and its login went only to a central executor (`agent_hub.requests.store.ORG_CENTRAL_KINDS`, the runner's `CENTRAL_ORG_KINDS`).
- Production runs no relay (`RELAY_URL`/`RELAY_LISTEN` unset), so the record could neither be logged in nor reach any session.
- The organization's first-program subscriptions are still released by the rule of before gate 3 of central-executor.md section 13.1: the session's own device holds the organization's credential key (`eligibility.eligible_owners`, `ORG_KEY_HOLDER`).
- The two records of one organization were held by two different rules.

### Owner decision (verbatim)

"das von mir hinterlegte gpt abo muss gleich hinterlegt sein wie die 77 claude abos"

Meaning, as the order states it: the subscription of the second program's family that the owner stored as their own record becomes a subscription of the organization DFX and serves every DFX session of that family, with the same ownership, access, release to sessions, measurement, renewal, display and administration as the organization's first-program subscriptions have in production today.
This is the owner's consent to use it for the tasks of every member.
It must work in production as it is now, without the relay.

### Decision

1. **One rule for both.**
   The organization's record of the second program's family is released to a session by exactly the function that releases the organization's first-program subscriptions (`agent_hub.models.access.released_owners`, the rule of `eligibility.eligible_owners`): the session's device holds the organization's credential key.
   `access._shared`, for the records of both programs, and `access._served` read the release through that one function; `org_relayed` is gone.
   When gate 3 brings the relay of [KONZEPT E-95](../KONZEPT.md#e-95), that change is made in `released_owners` for both, never for one of them alone.
   A refusal by the runner of the session's device bars the record for the session, as for every own and shared record (`limits.refused_by` with the session's device).
2. **Access on the device.**
   The runner of the session's device opens the organization's record with the organization's credential key, as it opens the organization's first-program subscriptions (`agent_runner.model.ordered._program_org` on the direct path for an order `shared` of the family).
   It opens only exactly the ordered record ID, else `unreadable`; never another record and never the owner's own (`model.gateways._ordered_entry` renews it in place).
   The gateway's stamp names the organization as the owner, so a move between the owner's own record and the organization's record is a new provisioning in both directions, also at equal versions (`model.gateways._ordered_entry` takes a change of the installed owner through `model.ordered.provide`, and `model.gateways.owner_target` renews only the same owner's record).
   The stamp names the record as well (`model.access.Stamp.record`, the own path and the organization's), taken from the header of the very record its secret opened from (`credentials.cache.opened_header`): another record of the same owner at the same version is a new provisioning.
   The device's cache takes a verified record of another ID in the place of the cached one, also at a lower version (`credentials.cache.gives_way`: a subscription of either kind and a GitHub connection); its reads and writes of one record at the hub run one after the other under one lock (`cache._fetch_lock`).
   A change of owner, record or pool entry whose credential the guest refuses or does not confirm withdraws the access at once (`model.gateways._renew`, `changes_holder`, `credential_undelivered`), also the first program's switch between the own subscription and the organization's; the former login never stays live.
   Without a stamp in the daemon (after its restart) the holder the session's row keeps decides (`model.gateways._same_holder_kept`, `runner.session.held_holder`, never a secret): the order (`_ordered_entry`), the renewal (`owner_target`) and a purge (`gateways._holds`) read the installed owner from it (`gateways.Holding.owner`, `access.owner_held`).
   Every delivery that can change the holder - start, resume, renewal and the delivery after `credential_missing` - writes ahead before the attempt (`access.before_delivery`): an empty holder becomes the holder it brings, another holder becomes unknown (NULL), and the daemon's stamp of another holder is dropped; a confirmed delivery keeps its holder (`access.keep_held`).
   Only a refusal that provably comes before the guest's hand-off (`guestlink.errors.credential_not_taken`: `404 not_found`, `400 request_invalid`) restores the former holder (`access.after_refusal`); every other failure - a lost answer, a 5xx, a refusal after the hand-off - counts as taken.
   `credential_missing` never empties the holder: a later report must not hide the holder of a change the guest took (`model.gateways.reprovision`).
   The same holder keeps the session on a failed delivery; another or an unknown holder is withdrawn (`gateways._undelivered`).
   An unknown holder decides conservatively: the order provisions anew, the renewal keeps what is installed without an order, and a purge of the session's owner or organization withdraws it.
   A further-program session provisioned before this change keeps its credential without an order until its next delivery, a one-time limit of the roll-out.
   A resume delivers only while the record it opened is still the cached one, checked under the session's lock (`access.record_present`, `prompts.resume`), so a purge between the opening and the delivery fails the resume.
   A first-program provisioning of the owner's own record named no record ID, so its stamp kept the ID of the record it opened from apart (`Stamp.opened`), and the check read that exactly this record is still cached (Review 2 of #2349 and of #2365).
   Amended on 2026-12-29: `Stamp.opened` is gone; the stamp of every program and access kind names the record in `Stamp.record`, which is compared and part of the holder, and the check reads that one (point "A provisioning names its record" below).
   A purge the listener skips, because the gateway still holds a pool entry, nothing or another kind, fails the resume as well, also when another record of that kind was cached after the purge at any version.
   A purge withdraws the credential from the sessions whose gateway holds it (`model.gateways.Holding.owner`, the owner the installed provisioning names): a member's session on the organization's record keeps it when the member's own login is deleted, and a purge of the organization's record withdraws it.
   Each session is decided under its own lock, on the owner and access kind of the provisioning installed then; a purge listener that runs inside one session's renewal takes no other session's lock and leaves the others to a task each (`gateways.on_purge`).
   Installed and proposed stay apart (the reviews of #2334): a start or resume only proposes the stamp it resolved (`access.Provisions.proposed`), installs it once its guest confirmed the delivery, drops it on every other exit, and sends nothing without one (`sessions.start.Starter._provision`).
   The row keeps the access kind with the holder (`runner.session.held_access`, written in one statement with `held_holder`); a subagent's in-place switch of the kind of the same holder writes no known kind ahead, and a purge decides such a subagent on both kinds of its gateway until one is confirmed (`gateways._kinds_now`).
   A binding to the organization's pool is no installed holder, since an order writes it before its delivery.
   Without an order the renewal renews only the entry installed or kept on the row (`gateways.Holding.entry`), and the pool's refresh opens the shared record a row keeps as its holder whatever the binding says (`operator.refresh_shared`, Review 2 of #2349).
   A bound session without an order whose holder is unknown is withdrawn only for an ended release of the bound entry, with that cause, and otherwise keeps what it holds: only an order or a verified end of a release takes an access away (owner decision on #2371; a grant taken back in the platform log ends the release, ADR-538 section 5a).
   A subagent whose order waits tests the entry its gateway holds, never the binding; for an unknown holder it tests the bound entry, or with only its origin the end of every release, and otherwise keeps it (`gateways._waiting`).
   A daemon restarted without a pool makes one for the complete list, also an empty one, when a session holds or is bound to a shared entry by its persisted state, so an ended release is still seen (`gateways._pool_evidence`, Review 2 of #2371).
   A row that holds an entry of the pool is renewed as such whatever its stored kind says, and a session of unknown holder that was bound to the pool once (`operator.used_pool`) is withdrawn once the complete list releases nothing for its organizations (`operator.Pool.releases_nothing`), since an interrupted move off the pool may have left an entry with the guest.
   Without an order the renewal follows the access kind the gateway holds, not a stale `model_access`, keeps a known holder of unknown kind without a delivery, and withdraws it on a reprovisioning (`gateways._held_session`, `gateways._unknown_holding`).
   An expired token of a verified shared record leaves the pool, but its verified sealed use stays, so an ended release is still seen (`operator.Pool.lapsed`).
   An expired token is never published, a failed check takes its entry out at once, and refreshes never overlap (`operator.Pool.refreshing`); an owner's stamp is reused only for the same access kind (`gateways.owner_target`); a missing list of shared subscriptions keeps a held entry and is never read as an ended release (`gateways._subscription_target`, `gateways._not_served`).
   What the gateway holds - holder, access kind, or unknown - is answered in one place (`gateways.holding`), and the target selection, the renewal, the reuse of the owner's stamp, the order's checks, a purge and a reprovisioning read only that answer; a holder whose evidence is missing is kept without an order, neither replaced by the owner's record nor withdrawn.
   That holds on a running daemon that keeps its pool too: an unknown holder, bound, with only its origin on the pool or waiting, is kept unless a complete list shows a verified end of its release.
   The runner migration `20261224013500_session_held_holder_backfill` gives a live session from before the holder was kept its holder before the first renewal - `entry:<file>` when bound, else `owner:<owner ID>` on its stored kind for the first program -, so no running session is stopped by the upgrade.
   Such a holder is a guess, since a NULL row may be a change of the holder that was cut off, so it is marked (`held_backfilled`) until a delivery or a withdrawal the guest took confirms the row, and a failed delivery of a marked holder withdraws the access as before (`credential_undelivered`).
   A confirmed stamp that matches an order still lets the row follow that order once - kind, label, key and the order's `seq` - without a second delivery (`gateways.taken`), and a shared token is checked for its expiry again where it is handed out (`operator.Pool.current`).
   A renewal decides on one refresh only: it reads the session's organizations before its refresh and consumes the refreshed pool without an await in between (`gateways.bound_target`, `gateways._release_ended`).
   A start's or resume's proposal lives only for its attempt and is gone on every exit, also a retry or a cancellation (`access.attempt`).
   A purge withdraws a matching or unknown holder despite a binding.
   A withdrawal or purge that waited for the session's lock reads the session's row again under it, so it reaches the VM a resume moved the session to (`gateways._current`).
   A reprovisioning after `credential_missing` that cannot deliver while the holder is unknown withdraws the access (`holder_unknown`): a main session with an order is paused and resumes under the start protocol, any other fails `model_access_unavailable`, so the unknown state always ends.
   In the relay form nothing changes: the central executor opens it as before (`relay.resolver.ExecutorResolver._organization`).
   Every device that holds the organization's key re-reads the record on its change notice (`credentials.identities.refresh` with `cache.ORG_KINDS`), and the hub notices every such holder, as for every record of the organization (`credentials.notices.note_change` without the former `central_kinds`).
3. **Login, read, write and renewal.**
   An admin's `program.login` naming the organization goes to every device that holds the organization's key, as its `claude.login` (`requests.store.org_device`; `ORG_CENTRAL_KINDS` is gone, the runner's `CENTRAL_ORG_KINDS` is empty, `GET /v1/me/devices?purpose=program_login&org=` lists every key holder).
   `GET/PUT /v1/device/credentials/{org}/openai_subscription` take every device that holds the key (`holds`, `writes_for`); the renewal without a request follows the rule of the organization's first-program subscriptions (`renewal.may_renew`): the elected device renews, and the device that wrote the stored version finishes a renewal it started before the election moved.
   A request authorizes exactly one owner (`requests.store.authorizes_write`): one that names the organization writes only the organization's record while its sender is an active admin, never the sender's own; one that names none writes only the sender's own.
   A `program.login` is bound to the record its first stored write named (`requests.store.bind_record`, `hub.request_binding`, before it `hub.device_request.credential_id`): a repeat of the write after a lost answer that names another record - the former owner's slot read empty after a move - is refused (`request_invalid`), so no second record of the login is ever created.
   A request without a binding may have written through the previous hub code, and that code serves a bound request's repeat without checking its binding, so no move of the login takes place while its former owner has any active `program.login`.
   The trigger `subscription_transfer_item_login_open` (migration `20261223233051_transfer_login_open_any`) refuses such an item for every writer, and the hub answers `409 conflict` with the reason `in_use`.
   Once the request was answered, failed or expired, no hub version lets it write, so no write of a request started before a move lands after it.
   The login's write holds the audit lock when it binds its request, and a device's response, the expiry, a new request and the job `requests.expire` lock request rows before they take the audit lock, so the write takes no lock on the request's row at all.
   The binding is a row of its own, `hub.request_binding` (migration `20261224005232_request_binding`), keyed by the request without a foreign key, whose check would lock the request's row again.
   Two writes of one request are serialized by the owner's lock (`records.lock_owner`), which each takes before any other lock, and the primary key refuses a second binding anyway.
   The request is read without a lock, as before #2325; a move takes the same owner's lock (`orgowned._lock_owners`), so a write that read its request active commits before any move of that login, and a write that starts after a move finds its request ended.
   A binding in `hub.device_request.credential_id`, written by the hub of #2325 or by the previous hub code during the roll-out or after a rollback, is copied by the migration and honoured as well; the column stays.
   After a rollback the previous hub code reads and writes the binding in that column alone, and a person may delete the record while its request is active, so a repeat that names a new record ID would find the column NULL.
   The trigger `device_request_binding_kept` (migration `20261224012514_request_binding_kept`) refuses a statement that sets the column of a request bound in `hub.request_binding` to another record (`check_violation`), for every writer.
   The previous code binds in the transaction of the record's insert, so its write rolls back as a whole and the request keeps its first record ID; it maps no database error, so it answers `500`.
   The runner does not repeat that answer (`credentials.cache._transient` repeats only `hub_unreachable`, after 1, 2 and 4 s), so the login ends as failed and the person logs in again.
   A repeat of the same sealed write, with the same record ID, after a deletion can store that record again under the previous code, as before this change.
   The trigger reads the table by its primary key without a lock, inside an update that holds the request's row already; the hub of this change never sets the column, and no deletion changes.
   The family's quota is read by the device that measures the first program's subscriptions of the same owner, a person or an organization (`usage.polling.polls_for`, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 2 as amended on 2026-12-27).
4. **The move without a new login.**
   `agent-platform subscriptions transfer --org <org_id> --program [--dry-run]` moves the person's one primary record of the kind to the organization's one primary record of it, by the job of ADR-1892 section 4 (`subscriptions.orgowned.PROGRAM_KINDS`).
   *Amended 2026-12-29 (section "The login of the own sessions moves for both programs (2026-12-29)"): `--id` and the web move the primary record of the first program by the same steps.*
   It keeps the record ID and seals the record again under the organization's newest epoch with the next version, updated in place - one record, so never two live copies of one login, whose refresh token the provider rotates.
   `--back --job <id>` is the way back by the same job, the dry run shows the record and moves nothing.
   A job towards an owner that holds a primary record of the kind already is `409 conflict` (`exists`).
   Every write of a job first locks both owners, the person and the organization, in the order of their IDs (`orgowned._lock_owners`), as every other write of a record locks its owner before the record (a renewal, a rotation), so no two of them wait for each other in a cycle.
   Each checks the caller's admin right and reads the job, the item and the record again once it holds the locks (a demotion holds the organization's row as well); so do the rotation of the organization's key and a device's write of the record: an early check before the owner's lock (a device that may not write takes none), the checks again under it.
   The device's early check reads the organization without a lock (`writes_for` with `share` off), so two writers never both hold its row shared and then wait for each other to take it exclusively; the check under the lock is the same one.
   A deletion of a record goes only while the record still has the owner it was authorized for, so a move committed while it waited is never undone.
   A renewal of the owner's own record never changes the installed owner: a gateway that holds the organization's record changes only by an order, which refuses an own login that does not open (`model.gateways._ordered_entry`), and without an order it keeps what it holds.
   A login has at most one outstanding item: the owners of a start are locked before its records' owners are read, and a second job of a login whose item is pending is `409 conflict` (`duplicate`) naming that job (`transfer_id`); a stopped move goes on with `--job <transfer_id>`, which the tool names in every refusal once a job exists (`renewal_due_job`, `transfer_pending`).
   A reservation nobody can finish never blocks the login: a new start releases a pending item that is older than an hour (`orgowned.RESERVATION_S`), whose job's starter is no active admin of its organization any more, or whose job moves the login to another organization (`failed` with the reason `released`).
   The record is one row whose owner changes only in the item's write, and that write holds the person's lock (`orgowned._lock_owners`), which every start, item and renewal of the login takes as well, so no release makes a second copy.
   An identical repeat of a start, also one at the same time, is answered with the stored job; another body under the same ID is `409 id_conflict`.
   Such an item takes no place of the bound of `MAX_SUBSCRIPTIONS` further subscriptions, which counts pending items of further subscriptions only, those of one agent program (`further_kind`, since the owner decision of 2026-12-24 below).
   *Amended 2026-12-28: it takes one as well, since the limit counts the primary record too ("Built: a limit per program", point 3).*
   A start reserves every record it moves, the primary and the further ones (`orgowned.start_transfer`), and the database holds at most one pending item per record (`subscription_transfer_item_one_pending`), so the bound never counts one login twice.
   The bound reads them by their own partial index (`orgowned._PENDING_FURTHER`, the mark `further` set on insert).
   A deleted record ends its pending items (`failed`, reason `deleted`, the trigger `credential_ends_transfer_items`), so every row the count reads is outstanding.
   The way back reads a record's last done move by its completion order (`done_seq`, numbered per record under both owners' locks by the trigger `subscription_transfer_item_done_seq`), never by the wall clock of `updated_at`, which two moves may share.
   A renewal during the move: a renewal stored before the item's write is a newer version, so the hub refuses the write `version_conflict`, and the tool opens the renewed version and seals that one.
   The tool moves no login whose access token is renewed within `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` (`renewal_due` with `retry_after`), so no renewal can start between the read and the write and be lost to the former owner.
   *Amended 2026-12-29: this holds for every login with a refresh token, of either program; one without is never renewed and moves at any time.*
   The moved record keeps its reading (`subscription_quota` follows it); the person's sessions on the former own record are decided again after the item's write.
   This replaces the subsection "The existing own login" of the amendment of 2026-12-21 (a new login of the organization, the own login kept as a fallback): the owner chose the move.
5. **Display.**
   The list of the organization's subscriptions a member's sessions may use (`subscriptions.shared.usable_by`) names the organization's record beside its first-program subscriptions.
   So "My subscriptions" (`GET /v1/me/subscriptions` `shared`, `GET /v1/me/subscriptions/summary`) shows it to every member as a subscription of the organization (source `shared`, provider of the family), and never as the person's own subscription ("Dein ChatGPT-Abo", source `program`).
   The session page names it by its ID to such a member, as the organization's other subscriptions (`models.explain`); `agent-platform subscriptions org` lists it under the organization (`program_subscriptions`, since 2026-12-27 in the one list `subscriptions`).
6. **What stays.**
   ADR-775 section 3 holds unchanged: a task that read production logs gets no session of the family and no reviewer (`review_child.LOGS_READ`), whichever record exists; for such tasks the isolated review of DFXswiss/agent#2221 remains.
   No model, program or credential falls back to another (decision 9).
   The runner version rises by one raise file of the kind `rule` (`runner_raises/PR-2227.json` of both packages): an older runner refuses the order `shared` of the family on its direct path (`order_invalid`, the hub then orders the owner's own record or a wait), reads the organization's record only as a central executor and refuses the organization's `program.login` on any other device.
   Since every holder of the organization's key is noticed of a change of the record (decision 2), such an older holder that is no central executor keeps the notice it never clears by a read, lists the organization in `credentials_changed` and refreshes at every reconcile until it is updated; this ends with the roll-out.

### What it means for [KONZEPT E-95](../KONZEPT.md#e-95)

- E-95 ("Jedes Abo misst und erneuert nur der zentrale Ausführer"; among devices only central executors read an organization's key) is still not built: its row in part D names the built state, an open gap, not an exception.
- The amendment of 2026-12-21 had applied E-95 to the organization's record of the second program alone, ahead of gate 3; this amendment withdraws that early application, so the record shares the open gap of the organization's first-program subscriptions: today every device that holds the organization's key reads, opens and may renew it.
- It widens no deviation: no other kind of record and no other device reads anything new, and no person's record is sealed to more devices.
- When gate 3 is built and the relay activated (central-executor.md section 13), both kinds of subscriptions of the organization move to E-95 together, by the one function `access.released_owners` and the login and read rules of ADR-1892 section 6.

## Amendment of 2026-12-24: several subscriptions of the second program per organization

### Owner order

This section paraphrases the owner's order of 2026-12-24; it quotes no words of it.
The organization DFX can hold several subscriptions of the second program, and the platform uses all of them for everybody in the organization, exactly as it does with the organization's first-program subscriptions.
The owner's standing rule in it, paraphrased as well: the subscriptions of both programs are treated exactly alike, with no difference in handling.
It supersedes the sentence "one record per organization, not a list" of the amendment of 2026-12-21 (decision 1).

### Defect

- An organization holds one subscription of the second program; while its weekly quota is used up, every Review 2 of the preferred model falls back to the base's model with the reason `quota`.
- A further seat of the program cannot be added: the check `credential_org_check` admits only the organization's primary record of the kind, and the unique index `credential_owner_primary` keeps that to one.

### Built: the store admits further records

1. The migration `20261224093007_org_program_subscriptions` widens two checks of `hub.credential`.
   - `credential_org_check`: an organization's `openai_subscription` record may be primary or not.
   - `credential_primary_check`: a record of this kind that is not primary belongs to an organization; a person keeps one login of it, the primary one.
     *Amended 2026-12-27 (section "Amendment of 2026-12-27: both programs alike for a person"): a person holds further ones as well.*
2. It writes no stored record: the organization's existing record keeps its ID, its bytes, its version and its primary mark, so it needs no new login, and the orders of running sessions, which name its ID, stay valid.
3. The trigger function `subscription_transfer_item_further` marks a transfer item of a further record of either program; an item of a primary record stays unmarked.
   The migration `20261224204425_transfer_item_program` keeps the program beside the mark, so the bound of a start counts one program (point 1 of "Design").
   Its `EXISTS` probe stays one probe of the primary key of `hub.credential` per inserted item, with a filter that names one more kind.
4. The migration creates no further record.
   The previous hub code runs on this schema unchanged: every reader that chooses a record reads the primary one only.
   The readers that take every record of an owner (`orgowned.rotate_org`, the addresses, `verdict._WARM`) choose none.

### Built: the hub chooses among the records

1. **The device feature.**
   A runner that keeps the organization's records by ID announces `model.program_records` (`features.PROGRAM_RECORDS`; "Built: the runner keeps the records by ID" below, point 9).
   The hub orders a further record only to a session on such a device (`Facts.takes_further`).
   Everything that says what can start counts one only while an active device that runs sessions, assigned to a workgroup of the organization, announced it (`shared.taking_further`).
   That holds for the reviewer's request, the live read of a task that cannot start the preferred model and the model picker, so what the hub names before a reviewer is asked for is what the request then decides.
   A list of the organization's subscriptions shows every record the database holds, and one no device opens as not usable (point 5).
   On every other device the decision judges the primary record alone by the functions it used before, so an organization with one record gets exactly the orders it got.
   A session's decision adds only one read there: the session's facts read whether the device announced the feature (one more column of `access.SESSION`).
   The devices of an organization are asked only once it holds a further record.
   In an admin's private organization the reviewer and the model picker (`choice._family_pool`) ask them as well.
   A reviewer's request always reads whether the organization holds a further record (`shared.org_further`).
   The next attempt of a refused reviewer repeats the reads of its request, also for an organization with one record: the records, their limits and readings, and in an admin's private organization those of the organizations it is served for.
2. **The choice** (`access.candidates`, `access.choose`).
   Amended on 2026-12-27: a lone primary record is judged by the same rule, and all records of all served organizations stand in one ranking.
   Each record is judged by its own limits, its own newest reading and its own need of a login; the marks under the organization's family key count for the primary one alone.
   A record that needs a login is refused, as an owner's own refused login is.
   Among the free ones the session keeps the one it runs on, unless it waits on it or got a `429` there; else the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides, then the fewest placements, then the ID (`access.order_key`).
   A record that is deferred, on probation or refused this session lately is passed over while another one is free; while none is, the session waits for the earliest release among them.
   A record the session's device does not hold the organization's key of, or whose signature does not verify, is not eligible and names no time to wait for: without another access the session ends `combination_unavailable`.
   The two locks of the first program's choice are taken before the placements are counted, and the decision log names every record with its reason, a record that refuses the session's model with `refuses_model` as the first program's.
3. **The reads.**
   The primary record is found first and the further ones by one statement of their own (`shared.ORG_FURTHER`, for the organizations of ADR-1907 `shared.ADMIN_FURTHER` under the same volume bound).
   Limits, readings, needs, probation and `429` marks are one statement each for all records and the placements two - the live ones and those since each reading (`access.PLACED`, `access.PLACED_SINCE`) -, never one per record (ADR-1191).
4. **The fallback of Review 2** (`review_child._access`, `review2_fallback.judged`).
   The preferred model stays while one record is usable; the reason is `quota` when none is and at least one is used up, and `credential` when every one needs a login.
   A record the hub's verdict does not verify, for example because its writer is no admin of the organization any more, counts as not held (`review_child._verified`, amended on 2026-12-27).
   When only a further record is usable, the reviewer is placed only on a device that announced the feature (`Combination.needs`, `placement.device_for`); where no other device that announced it could ever start the reviewer, the reason is `no_device`.
   Whatever record is usable, a new child goes only to a device that opens one of them (`Combination.devices`, `opening.serving`): by the key of the record's owner, that feature and, for a record of the operator's pool alone, a platform device.
   Its next attempt and the sweep ask for these devices anew; while no device holds the key yet, the feature and the kind of the device decide alone.
   The next attempt of a reviewer a device refused for lack of capacity is judged again at that moment by the same rule (`child_retry.usable`), for an organization with one record too.
   When no access is usable it falls back at once with that reason, `quota` or `credential`; when only a further record is and no other device that opens it could ever start the attempt, with `no_device`.
   So a used-up primary record beside a free further one that no device of the organization opens gives `quota`, as at the request.
   When every subscription is used up and the owner holds an API key of the family, the attempt runs on that key.
   The reverse holds as well: the attempt of a reviewer that was refused on the owner's API key runs on a subscription once one is usable again.
   An attempt whose model no base prefers any more has no model to fall back to; it takes over the combination of the refused reviewer, and the sweep asks only which feature it needs (`child_retry.needed`).
5. **The views.**
   "My subscriptions", its summary and its usage list every record of the organization for its members.
   A further record no device opens is shown with its reading and as not usable without a release, as a refused subscription is (`quotas.unopened`), and it counts as not usable in every figure.
   The model picker offers the program on a further record alone once a device opens it.
   The statements that ask whether a task can start the preferred model at all name the tasks without a primary and an own record, and count a further record by the rule of point 1 (`review2_fallback.NO_ACCESS`, `HOLDS_FURTHER`, `_unstartable`).

### Built: the runner keeps the records by ID

1. **Where a record is kept.**
   The organization's primary record stays where it was, in `runner.credential_cache` under the organization and the kind, and keeps its endpoint `/v1/device/credentials/{org}/openai_subscription`.
   Every further record is kept by its ID in `runner.subscription_cache` and read and written by its ID, as the first program's further subscriptions are; no record evicts another.
   Every reader of that table names the kind of record it reads, so no reader of one program meets a record of the other.
2. **The opening** (`agent_runner.credentials.program_records.opened`).
   An order opens exactly the record it names, from this device's store or read by its ID, with at most three reads of the hub and none repeated.
   Another ID is `unreadable`, and `absent` when the organization holds no record at all; never another record and never the owner's own.
   The sessions of the central model relay open the organization's record by the same function.
3. **The upgrade stops no session.**
   The primary record, its stamp and the holder in the session's row (`owner:<organization>:<record>`) are read and written exactly as before, and its row is not moved.
   So a running session keeps its holder, nothing is withdrawn and nobody logs in again; a rollback finds the same row as well.
4. **The pending renewals** (runner migration `20261224224035_program_renewal`).
   `runner.program_renewal` holds one row per further record, by its ID, so two renewals of one organization never overwrite each other, and each rotated refresh token keeps its only copy until the hub confirmed it.
   The pending renewal of a primary record, an organization's or a person's, stays in `runner.credential_renewal`, the table the release before reads.
   So a rollback of the runner keeps a pending renewal of the primary record: the older runner finds it and writes it to the hub, and a renewal the older one leaves pending is found by the newer one.
5. **The renewal.**
   The elected device renews every record of the organization, the primary one as before and each further one by its ID, with the steps of the first program: store first, a write pinned to the replaced refresh token, a newer login wins.
   It reads the organization's list again on the change notice and at the interval of the first program's list, and seals a record again after a rotation of the organization's key.
   A pending renewal goes with its record, but only on proof, for both programs: it is the only copy of the rotated refresh token.
   The hub answers the write of a record it does not hold with `forbidden` and its read by ID with `404`, and it answers a device that lost the owner's key exactly the same for a record it still holds.
   So the owner's list decides (`subscriptions.held_at_hub`, since #2756): the hub gives it only to a device that may read the records, and it names every one of them.
   A list that does not name the record ends the pending renewal; without a list it stays, and the log says why.
   Since #2780 this holds for the second program's primary record as well, an organization's or a person's; before, one `404` of its read ended its pending renewal.
   A hub below `subscriptions.api` 9 does not list the second program's records, so towards it the pending renewal of a primary record stays (`record=unproven reason=hub_api` in the log).
   While `multi_agent` is off the hub answers the second program's list empty, so an empty one counts, for a pending renewal and for the purge of cached records, only when the device state read after it announces `subscriptions.api` 9.
   A pending renewal wins over the mark `renewal_refused` that another device wrote over exactly the renewed version, as in the first program; a mark of a later login ends it ([ADR-092](092-full-subscription-login-and-renewal-on-the-device.md) section 2).
6. **The withdrawal.**
   A deleted record is purged by its ID and withdrawn from the sessions that hold exactly it.
   A session that holds another record of the organization keeps it while this device still caches that one; an unknown holder is withdrawn, as before.
   The hub keeps one change notice for all records of the kind, and the read of the primary one clears it as the list does.
   So a device reads the list first and the primary record only once the list was read (`program_records.reread`, since #2756 in place of the read in `identities.refresh`); a failed list leaves the notice to the next reconcile.
   The list clears the notice before the listed records are read; when such a read then fails for the moment, the device remembers the owner in memory and reads its records again with the next reconcile (`cache.unread`).
   Every device that holds the organization's key and does not renew its records also reads the list every 900 seconds, and the primary record when the list shows a change of it (`ProgramRenewer._follow`), so a change whose notice was cleared before the device read it reaches it within about 15 minutes.
   The first program has no such read: a device the hub does not name for the owner reads its records again on the notice, or when a shared token it uses has expired.
7. **The login.**
   `program.login` for an organization takes `subscription_id`, `name` and `note`; without `subscription_id` it writes the primary record, as before.
   The logins of different records run side by side.
   A new login keeps the record's `name` and `note` unless it names them, and its `email` while the account is the same one.
   A person's request that names one of the three fails: a person holds one record.
   *Amended 2026-12-27 (section "Amendment of 2026-12-27: both programs alike for a person"): a person can hold several records, and the request may name one of them with its `name` and `note`.*
8. **The report of a needed login.**
   The renewing device reports per record ID what the record needs (`quota.need` with `unavailable`), and reads no quota for it.
   It sends a report once per change, and a report without a need clears that record's need.
   The hub keeps it for the kind (`agent_hub.subscriptions.need`) and passes a record over whose renewal the provider refused (`access.NEEDS_LOGIN`).
   It tells the organization's admins once per record, as for the first program's subscriptions.
   *Amended 2026-12-27 (section "Built: the need of every login"): the same report covers a person's record, and it follows the readings of the usage endpoint.*
9. **The announcement.**
   The runner announces `model.program_records`, with the raise file of the runner version (ADR-1299).
   It lists, renews and reports records by ID only towards a hub that announces `subscriptions.api` 9; towards an older one it does what the release before did.
   The hub announces 9 since the same change, while `multi_agent` is on: its routes by record ID exist ("Built: the records are managed by ID"), and the feature promises a renewal of each record.

### Design

These points bind the changes that build the rest; "Not built" below names what is missing.

1. **The record.**
   A further record of the organization is never primary and is addressed by its ID, like the organization's first-program subscriptions.
   The existing record stays primary, which only means that the older endpoints address it (ADR-090); no reader takes the mark for a preference, and an organization may hold further records without a primary one.
   A record may name `name`, `note` and `email` as the first program's does; the fields are optional, so every stored body stays valid.
   The ownership is the release: `access.released_owners` releases every record of the organization by the one rule for both programs, so no record is sealed again and none needs a `use`.
   Each agent program has a limit of its own: an organization holds at most `records.MAX_SUBSCRIPTIONS` (200) further records of the first program and as many of the second.
   This is a decision of the owner of 2026-12-24 and no choice of the session: the owner wants the subscriptions of one program never to take places of the other's.
   It replaces the one limit over both programs that this point named before; the bounds of a rotation, of the addresses and of a transfer follow it ("Built: a limit per program").
2. **The choice.**
   The hub judges each record of the organization by its own limits, its own reading and its own need of a login, with a fixed number of statements however many records there are (ADR-1191).
   Usable ones are ranked by the rule of the first program; one without a reading comes last.
   A used-up record or one that needs a login is passed over, and the next one is taken.
   Marks the hub keeps under the organization's family key (`limits.own_key`) count for the existing record only.
   A session of an admin's private organization ([ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)) reads the records the same way, under its volume limit.
3. **The fallback of Review 2.**
   The preferred model stays while one record of the organization or the owner's own access is usable.
   The reason is `quota` only when none is usable and at least one is used up, and `credential` when every one needs a login.
   Each fallback is recorded as before.
4. **A record that needs a login.**
   The device that renews the records reports the need per record ID; that report reads no quota.
5. **The runner.**
   It keeps the organization's further records by ID (`runner.subscription_cache`), and its pending renewals by record ID.
   A pending renewal kept per owner and kind would let a second record overwrite the only copy of a refresh token the provider rotated.
   The installed holder keeps its form `owner:<organization>` with the record in the stamp, so no running session changes its holder by the upgrade; the records do not move into `operator.Pool`.
6. **Older versions.**
   A runner that keeps the records by ID announces it as a device feature, and the hub orders a further record only to such a device.
   The existing record keeps working on every runner through the older endpoint, and a `program.login` that names no record means the primary one.
   A device's list of subscriptions names records of the second program only when the device asks for them.
7. **The switch.**
   The feature switch `org_program_subscriptions` guards only the creation of a further record; every reader that chooses a record handles several whatever the switch, so switching it off strands none.
   It goes on in an environment only once every device that holds an organization's credential key announces the feature of point 6: an older device that is elected to renew would leave a further record unrenewed.
8. **One account, one record.**
   The hub cannot see that two records are logins of one account, which share one quota; the admin's client, which opens them, refuses such a login or move with its reason.

### Built: the records are managed by ID

1. **The rights and the forms.**
   The routes by ID (`GET`, `PUT` and `DELETE /v1/subscriptions/{id}` and its `/limits`) serve every record of the organization, the primary one included, for every active admin, by the code of the first program (`orgowned.manageable`).
   A rename, a note and a logout are writes of the next version; the logged-out form is a body without a token and with `relogin` `logged_out`.
   This closes the gap that the organization's record had no route to log it out or to remove it.
2. **The switch.**
   The switch `org_program_subscriptions` is asked only where a further record is created: the browser's `PUT`, the device's `PUT`, a `program.login` for a new record and a transfer that adds one (amendment of 2026-12-25).
   A stored record is read, written and removed whatever it says, and a removal is possible even while `multi_agent` is off.
   Wherever the switch is on, an organization can reach 422 records.
   At that volume the rotation in one request took up to 117.9 ms and the list right after a restart up to 125.7 ms (test run tr-935344490aab), until #2714 is in: the rotation in parts and the checks before the first request ("Built: a limit per program" points 5 and 6).
   So the switch goes on in no staging or production environment before #2714 is in `develop` and a run proves both requests within 100 ms with both programs full.
   Where the switch was never on, an organization holds at most 222 records: 200 of the first program, 20 company GitHub records, the primary record of the second program and the KAS login.
   So the volume of those figures cannot occur there; switching it off again removes no stored record.
3. **The list.**
   `program_records` of `GET /v1/orgs/{org}/subscriptions` names every record with its reading, state and need, the primary one first; an older client reads `kind` and `record` as before.
   *Amended 2026-12-27 (section "Built: one list and one shape"): a client that asks with `list=one` gets one array for both kinds.*
4. **The login.**
   A `program.login` may name its subscription (`subscription_id`, and `slot` in plaintext); without one it is the primary record's.
   Logins of different records run side by side.
   The hub binds the request to the record, so it creates that record once.
   A record an admin removed is never created again by a login: neither by one that was open at the removal nor by a new one that names its ID (`records.removed`, the audit of the deletion).
   It stores such a login only for a device that announced `model.program_records`: an older runner would write it into the primary record.
5. **The devices.**
   A holder of the organization's key lists the records with `kind`, reads each by its ID, and renews each by the rules of the first program (`renewal.may_renew`); the primary one keeps its own route.
6. **The bound.**
   `MAX_SUBSCRIPTIONS` holds for each program by itself (`records.held_subscriptions`), for a client, a login and a transfer; see the next section.

### Built: a limit per program

The owner decision of 2026-12-24 in point 1 of "Design"; it had to be built before the switch `org_program_subscriptions` may go on in a staging or production environment.

1. **The count.**
   `records.held_subscriptions` counts the records of one kind: every one of the first program, the further ones of the second; the primary record of the second program takes no place.
   A person's limit is unchanged: a person holds further records of the first program only.
   *Amended 2026-12-27 (section "Amendment of 2026-12-27: both programs alike for a person"): the limit counts every record of a kind, the primary one included, for a person and an organization.*
2. **The refusal.**
   One record beyond a limit is `size_exceeded` whose `detail.reason` names the program, `first_program_full` or `second_program_full` (`records.program_full`), since the other program may have places left.
   It answers an admin's client, a `program.login` for a new record before anybody signs in, a login that ends after the limit was reached, and a transfer.
3. **The transfer.**
   A start counts what the new owner holds of the program it moves and the pending items of that program (`orgowned._PENDING_FURTHER`); an item is judged again at its write.
   The migration `20261224204425_transfer_item_program` adds `subscription_transfer_item.further_kind`, which the trigger `subscription_transfer_item_further` sets with the mark, and the partial index that starts with the target and the program.
   *Amended 2026-12-28: a start marks every item it inserts with its program, also one that becomes the new owner's primary record.
   Before, two jobs could both reserve the last place while the owner held 199 further records and no primary one, and one accepted job could not finish.*
   The previous hub code runs on this schema unchanged.
4. **What relied on one limit over both programs.**
   - A rotation of the organization's key carries every record: 400 further subscriptions, 20 company GitHub records, the primary record of the second program and the KAS login, 422 in all.
     One request kept the 222 of before until 2026-12-27 and takes 100 since (`orgowned.MAX_ROTATED`); more records come in parts (point 5).
   - `addresses` of `GET /v1/orgs/{org}/subscriptions?records=sealed` names the subscriptions of both programs, 401 (201 before).
   - `subscriptions`, `records` and a device's list name one program each, and one transfer moves one program, so their bounds stay.
   - The body of a part and of the end stays within the default of every route (1 MiB), so neither is one of the open 4 MiB calls of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 5: the agent tool sends at most 100 records and 900 KiB of ciphertext in base64url in one.
   - The runner bounds its open login flows per person and kind already (`agent_runner.requests.service.MAX_SLOTS`, 200) and counts no records; the agent tool and the web client count and show the limit per program with their own changes.
5. **A rotation in parts.**
   ADR-1191 lets longer work leave the request path and never raises the limit.
   One request that checks 422 signatures and writes 422 records took up to 117.9 ms ([M73](../hub-call-inventory/M73.md)).
   So the client of an admin uploads the records sealed under the next epoch in parts of at most 100 (`POST /v1/orgs/{org}/credentials/rotations/{id}/records`, `orgowned.put_rotation_records`), and one request then switches the key (`.../finish`, `orgowned.finish_rotation`).
   - Every step passes the gate of the rotation in one request: an active admin, judged again under the organization's lock, the next epoch, and no session while the organization holds its KAS login.
   - A part checks each signature, and that each record is the next version of one the organization holds, and stores it in `org_rotation_record` (migration `20261225014115_org_rotation_record`).
     The key and the stored records stay as they are.
   - The end writes the epoch, its wraps and every record in one transaction, the records by one statement from the table.
     The upload must hold exactly the organization's records with their next versions, from the same person and under the signing key the caller has now.
     One missing, extra or stale record, or one of another rotation or another admin, is `409 version_conflict` and changes nothing.
     A record given twice is refused with its part; the same part again, after a lost answer, changes nothing.
   - An upload belongs to the person (`user_id`), and the person's own agent counts as the person: a person has one open upload per organization, and the first part of a new rotation removes the former one, whoever of the two made it.
     The records still carry the signature of the one that sealed them, so one finishes only what it signed itself.
     The job `subscriptions.prune_rotations` removes used uploads and those older than an hour, outside every request.
     It takes the lock of the organization that every step of a rotation holds and leaves out an organization whose lock is held (`SKIP LOCKED`), so the job and a request never wait for each other's rows in a circle.
   - One rotation holds at most 4 MiB of ciphertext over all of its parts (`orgowned.MAX_UPLOAD_BYTES`).
     The part that passes this is `size_exceeded` with the reason `rotation_too_large`; nothing of it is stored, and the key stays.
     Without a bound the end would copy up to 422 records of 64 KiB, about 26 MiB, in one statement.
   - Each step makes a fixed number of indexed statements, whatever the number of records.
   - A rotation of at most 100 records stays one request (222 until 2026-12-27), so an agent tool from before works up to that size.
     Beyond it the hub answers `size_exceeded` with the reason `rotation_in_parts`; the agent tool of this change uploads in parts by itself.
     Amended on 2026-12-27: that request takes at most 1 MiB of ciphertext as well, in characters of base64url over all records (`orgowned.MAX_ROTATED_CHARS`), with the same refusal beyond it, before any signature is checked.
     With a body of 4 MiB the slowest of ten rotations of test run tr-62b31d3487a5 took 129.5 ms, the longest statement 55.8 ms ([M73](../hub-call-inventory/M73.md)).
     The agent tool goes in parts above 900 KiB of ciphertext, the bound of one part (`orgsubs.PART_BYTES`), so it never meets the refusal; an older one works up to 1 MiB.
     Amended again on 2026-12-27: 100 records in place of 222, as many as a part.
     With 222 records the slowest rotation of test run tr-cf189852a855 still took 122.3 ms, its longest statement 28.8 ms: the request checks every signature and writes every record, so only fewer records shorten it.
     An agent tool from before that change gets `rotation_in_parts` for an organization with 101 to 222 records and has to be updated.
6. **The list right after a restart.**
   The hub keeps the result of each signature check in its process, by a digest of the exact stored bytes and the key (`verdict._signed_epoch`), and a write keeps the check it made (`verdict.keep`).
   A restart loses them; until now the job `subscriptions.warm_signatures` made them again right after the hub had begun to serve, so the first list of a full organization checked 400 signatures itself (up to 125.7 ms).
   Now the hub waits for that job before it serves its first request (`at_start`), for both programs and for the uploaded records of an open rotation.
   A failure in it is logged and never stops the start; a verdict that finds no kept check still makes it, so no record counts as verified without one; the list alone leaves it to point 7.
7. **The list makes no signature check in its request.**
   A kept check can still be missing: for a record beyond the 8,192 kept ones, after an author's signing key changed, and after a pass of `subscriptions.warm_signatures` that failed.
   - `GET /v1/orgs/{org}/subscriptions`, plain and with `records=sealed`, asks for the verdicts without making a check (`verdict.verdicts` with `check` off, `summary.org_asking`).
     A record without a kept check gets a third answer, `unchecked`: neither verified nor refused.
     The list names those records in `unchecked {count,subscriptions}` and never in `owner_requests`, so nothing unchecked counts as verified and nothing is left out in silence.
   - Right after the answer one background thread of the hub makes these checks (`agent_hub.subscriptions.checks`, `verdict.check`): 20 records per transaction with a pause of 20 ms between two, one hand-over per organization at a time.
     They are handed over once the last byte of the answer is sent (`checks.answered`); a thread started before would run beside the rest of the same request.
     The next read finds them kept.
     A check that failed is logged (`subscriptions.check_signatures`), its record stays named, and the read that names it hands it over again.
   - Only the list asks without a check.
     The tile "Needs a decision", the figures of "My subscriptions", the choice of a session's subscription and the health count make a missing check themselves, as before, and never meet `unchecked`; a renewal, a transfer and a rotation check the signature of every record they write.
   - The admin's web page says how many checks are open and offers to read again; `subscriptions org` names the subscriptions in `unchecked` while there are any.
     Both check the signature of a record themselves before they open it, whatever the hub says.
   - Not chosen: more kept checks (a changed key still leaves none), stored results (a new statement of trust in the database, see "Decisions of the orchestrator"), and a part of the checks in the request (the request would still make some).
     The stored verdicts of the access decision ([ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md)) hold the released further records of the first program and the released records of the second one, and a changed key voids them as well.
     The outage check of an organization reads both there; the decision asks for the verdict of the second program's records itself, with these kept checks (ADR-1963 section 1b).
     A job that polls would only be later than the thread right after the answer, and the worker of the notifications would hold those up behind up to 401 checks.

The condition for the switch is point 2 of "Built: the records are managed by ID" above, and a second one: the list must check no signature in the request any more in the two cases that "The checks are made before the first request, not stored" below names.
Point 7 does that.
The owner lifted the second condition on 2026-12-26 for the activation of #2800 alone, which came before point 7; `src/agent_hub/features.json` holds the current values of the switch.
The limit of 100 ms stays in force; until point 7 runs in an environment where the switch is on, the list can still make the missing checks in its request there.
Test run tr-08a29fa158fa (2026-12-24, commit dac6882a) measured points 5 and 6 with 422 records, three times: the end of a rotation at most 20.1 ms, the list at most 56.1 ms, its first call right after a restart included ([M73](../hub-call-inventory/M73.md)).
Test run tr-097b6594947e (2026-12-25, commit 05893774) measured them three times also at the largest size, 4 MiB of ciphertext: a part at most 33.2 ms, the end 43.7 ms with its longest statement at 32.9 ms, and the list at most 59.5 ms.
Test run tr-b34fbc2ef0f8 (2026-12-26, commit fdd9c6c7) measured point 7 with 422 records and no kept check, 60 requests per case: no signature check in any request, where develop made 401, and the list at most 70.7 ms, on develop 98.1 ms on the same machine ([M73](../hub-call-inventory/M73.md)).

### Built: the transfer, the commands and the web (amendment of 2026-12-25)

The owner's order of 2026-12-25: "good.
Build it complete in one go: add, move, move back, list, delete for both programs, on the web and by command."

1. **The transfer.**
   A person's own login of the second program moves to an organization whether that holds one or not: it becomes the primary record while there is none, else a further one with the same ID.
   What it becomes is judged at the write of the item (`orgowned`), under the lock of the organization, so two moves at once never make two primary records.
   The way back takes a further record as well as the primary one, only for the person who moved it there; a person holds one login of the kind, so a second one is refused with `exists`.
   *Amended 2026-12-27 (section "Amendment of 2026-12-27: both programs alike for a person"): a second one becomes a further record of the person.*
   No new switch guards it: where `org_program_subscriptions` is off, a move that would create a further record is refused with `exists`, as before.
2. **The check of point 8.**
   The client that opens both records compares them, since the hub cannot: the same address, ignoring case, and no two different accounts.
   The account ID alone decides nothing, because the members of a team share it, each with a quota of their own; a login without an address is compared with none.
   *Amended 2026-12-28: a pasted token names its account in its own claims, since its record holds no account ID; the clients read it there, as the `account_ref` does.*
   A move of such a login is refused before any job (`same_account`).
   *Amended 2026-12-28: a move by domain (`transfer --domain`) compares every match for both programs, also with the other matches, leaves the ones of a known account out and moves the others; a login of the first program names no account, so its address alone decides.*
   *Amended 2026-12-28: a move of one subscription (`transfer --id`, `--program` and the web) compares it for both programs with the same refusal (`same_account`).
   A record that names no address is not compared: it is named in `not_compared` with `no_address`, is never a duplicate and never stops a move.*
   *A move compares only records that hold a login, as the check after a login does: a logged-out record on either side has no account to compare and uses no quota, also when it keeps an address.
   So it is no duplicate, is not named in `not_compared`, moves itself, and never keeps a login of the same address from moving.*
   *The hub refuses no transfer for a duplicate account, of neither program: it sees no address, and it knows an account only by the `account_ref` of an upload or a measurement, which a record may lack and which may still be the one of a replaced login.*
   A login learns its account only at the provider, and the device stores the record itself, so the client that started the login compares it once it is stored.
   When another record of the organization, written before this one, is a login of the same account, the client takes the new login back and says so with that record and the place to end the login at the provider (`same_account_login`): a record this login made is removed, and one that existed is logged out and keeps its name and note.
   "Written before" is the time in the signed headers, which every renewal and every change of a name signs again.
   Right after a login that is the new login; when the other record was written since, both stay and are marked in the lists, and a check repeated after a later write of its own record can take the earlier login back instead.
   When the comparison itself fails, the command names the call that repeats it and the web offers to check again; neither says the login is fine.
   A record of the organization that does not open at the client is not compared, and the client says so, for a move and for a login: the command names each with its reason (`not_compared`), and the web names them before it closes the form.
   The move and the login stay, since the account of such a record is unknown and not known to be the same.
   When the login's own record does not open, it was compared with none: the web says that the check failed, and the command names that record too.
   A client that is closed before the login ends compares nothing, and a hub that names no `subscription_id` in the answered request gives it nothing to compare; such a record stays marked in the lists of the agent tool and the web.
3. **The commands.**
   `subscriptions add --for-org <org>` adds a subscription the organization owns, with `--program` one of the second program.
   `subscriptions login`, `rename`, `note`, `logout` and `remove` take a record of either program by its ID, and `subscriptions org` lists both with name, note, state and need.
   `subscriptions transfer --id <subscription>` moves one own subscription of either program, and `--back --id` brings one back that the caller moved, whichever client moved it.
   `use` and `mailbox` refuse a record of the second program: its release is the ownership, and its login needs no mailbox.
   *Amended 2026-12-27 (section "Amendment of 2026-12-27: both programs alike for a person"): `use` takes a record of either program.*
   *Amended a second time on 2026-12-27 (section "Amendment of 2026-12-27: one login for both programs"): `mailbox` and every login option take a record of either program.*
4. **The web.**
   "Manage subscriptions" lists the subscriptions of one organization of both programs for its admins, with the same card and actions as the own ones, and adds one of either program (06-web.md section 8.2).
   "Move to an organization" and "Move back to me" do what the command does.
   Amended 2026-12-27: the own list of that page holds the person's own login of the second program as well, and every row of both lists names its provider.
5. **The plain login.**
   The primary record is logged in without its ID as long as it holds no name, no note and no mailbox, because every device takes that login.
   One that holds a mailbox, or does not open at the client, goes only to a device of `program_parallel`: an older runner stores the login without the mailbox.
   Every other record is logged in by its ID, which only a device with `model.program_records` takes; another one is refused with its reason before anybody signs in.
   Amended 2026-12-28: every login without an ID goes only to a device of `program_parallel` ("A write replaces exactly the record it read", point 4).
   Amended 2026-12-28: both clients add every new subscription of an organization by a new ID, also the first one without a name and a note, because their list can be out of date and a login without an ID would then replace a login that is stored.
6. **The list of shared subscriptions.**
   A row of `shared` of `GET /v1/me/subscriptions` names its provider family (`provider`), so a page never shows a record of the second program under the first one's name.
7. **The waiting logins.**
   `owner_requests` of `GET /v1/orgs/{org}/subscriptions`, the tile "Needs a decision" and the count of `GET /v1/health/subscriptions` name the waiting records of both programs by one rule, those of the second one while `multi_agent` is on.
   So "Waiting for your login or check" on "My subscriptions" lists them with their login.
   Amended 2026-12-26: that list is the page `/subscriptions/orgs` of its own, which "My subscriptions" links ([ADR-796](796-calm-pages.md) section 13).
8. **The place to end a login.**
   `DELETE /v1/subscriptions/{id}` answers the kind of the removed record, so `subscriptions remove` names the page of the right provider, also while `multi_agent` is off.
   When neither the hub nor the list names the kind, the command names no page.

### Decisions of the orchestrator

The session that runs this task took these decisions under the owner's order; they are no owner decisions.

- **The checks are made before the first request, not stored.**
  The choice of the orchestrator's developer for point 6 of "Built: a limit per program".
  A stored result would be a new statement of trust in the database, with its own rules for every change of a record or a key.
  The results the hub keeps already are bound to the exact bytes and the key, no request of a client writes one, and the hub runs as one process, so making them before it serves closes the window without a new store.
  The start takes longer by the checks: 0.12 to 0.24 s per 1,000 records as measured in [V7](../hub-call-inventory/V7.md), for at most 8,192 records.
  Two cases find no kept check: records beyond those 8,192, and the first read after an author's signing key changed.
  With both programs full that was up to 400 checks in one list, which took up to 125.7 ms.
  Taking them out of the request needs an answer for a record whose check is not made yet, in the contract and in every client that shows a verdict, and work that makes the check at once; a higher number of kept checks alone would not cover the changed key.
  With the checks kept, the list of 422 records took at most 41.9 ms and with `records=sealed` 59.5 ms (the slowest of test runs tr-08a29fa158fa and tr-097b6594947e), so the ordinary list keeps to 100 ms up to the limits in force.
  The two cases are the follow-up "the list answers without a signature check in the request", a condition for the switch `org_program_subscriptions` in staging and production; point 7 of "Built: a limit per program" is that change.
- **An upload is bounded in bytes; its copy stays in the request that switches the key.**
  The choice of the orchestrator's developer for point 5 of "Built: a limit per program".
  Copying the records after the switch would leave the organization between two keys, with records its members cannot open; that all records switch at once is the rule of the rotation since [ADR-1892](1892-subscriptions-owned-by-an-organization.md).
  The rotation in one request was always bounded by its body of 4 MiB, about 3 MiB of ciphertext; 4 MiB of ciphertext leaves every organization that could rotate before able to, and 422 records about 9.9 KiB each.
  A measurement of the statements alone, outside the hub (PostgreSQL 16, 1 core, 2026-12-25, 422 records, eight turns, the slowest): the copy of 4 MiB took 15.1 ms and its commit 18.5, 8 MiB 78.8 and 18.1, 26 MiB 127.5 and 9.6; the removal of the former upload 1.2 ms at 4 MiB.
- **The quota is read as the first program's is.**
  The elected device that holds the key reads it per record, because the order asks for equal handling and for the quota of each subscription, and the owner decision of 2026-12-23 asks for the same measurement.
  This holds for the records of a person as well, by one election and one acceptance rule for both programs (`usage.polling.polls_for`), and replaces the rule of 2026-12-22 that only a central executor reads them.
  Both programs move to [KONZEPT E-95](../KONZEPT.md#e-95) together at gate 3.
- **The precedence is the first program's.**
  The order says to follow the first program's rule where the two differ, and they do.
  The second program goes through the first program's walk unchanged, one code path and not a copy: with its crossing rule (`access.barred`), the person's setting `fallback_own_to_dfx` and the task's consent.
  By that rule a member who has an own subscription of the family gets the organization's only with the setting or the consent; then the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides between them.
  A member without an own one, or whose own one is refused or needs a login, gets the organization's.
  The consequence: a member whose own login of the family is used up and who has neither the setting nor the consent is not served by the organization's records, even while one is free; a Review 2 of that member's task then falls back to the base's model.
  `review_child._access` decides by the same function as the walk, so that fallback is recorded with its reason at the request, not only when the reviewer starts.
  Until the change that builds the precedence, today's order stays: the organization's records come first, then the owner's own (decision 3 of the amendment of 2026-12-21).
- **A deferred record serves when nothing else is free.**
  The first program lets a new session wait there; an organization's only record of the second program serves while it is deferred, and an organization that holds several is not worse off.
  Both programs meet when the second one goes through the first one's walk.
- **What can start is gated by the devices, what exists is shown.**
  The hub never announces the preferred model for a task whose reviewer would then fall back with `credential`, and a list never hides a record an admin stored.
  The mark "not usable" is the existing state of a refused subscription, so no contract and no page changes.
- **An only record that needs a login is judged as before.**
  A primary record that needs a login is refused at the request only once the organization holds a further one; alone it is still ordered, and the reviewer fails before it works.
  Judging it alike alone changes what an organization with one record gets on every device; the runner's part reports the need of that record too, and the hub's judgement of it stays a change of its own ("Not built").
- **The primary record stays in its cache of before.**
  Moving it into the table by ID would need a copy, and a rollback would then find no record or an old one; the older endpoint addresses it by owner and kind anyway.
- **The pending renewal of a primary record stays in its table of before.**
  A copy in the new table would not do: the older runner would not find what the newer one stored, or the newer one not what the older one left, and either would send a refresh token the provider has replaced, which loses the login.
- **A pending renewal of a further record waits during a rollback** in the table by record ID, which the release before does not read, and is written once the newer runner is back.
- **The needed login of a record of the second program is always the admin's** (`blocker` `manual`): its login is a device code, which the platform cannot enter by itself.
  *Amended 2026-12-27 (section "Amendment of 2026-12-27: one login for both programs"): the platform enters it by itself where it holds a mailbox to sign in with.*
- **The further records are read by a second statement, only for a device that opens them**, so on every other device the choice reads the primary record alone, as before.
- **The sentence "one record per organization, not a list" is superseded** by the order itself.
- **The web offers for both programs what it offers for the first one.**
  Managing an organization's subscriptions fully in the web, for both programs, is built since the amendment of 2026-12-25; before, the web offered the waiting ones of the first program with their login and mailbox actions.

### Built: every list names the provider (amendment of 2026-12-27)

A list that holds subscriptions of both programs must say which entry is which; the agent tool listed them together without a word on it, so nobody could tell how many of each an organization holds.

1. **One field, one vocabulary.**
   Every entry names its provider family in `provider`, the field and the values `GET /v1/me/subscriptions/summary` and `shared` of `GET /v1/me/subscriptions` had already: `claude` for a `claude_subscription` record, `openai` for an `openai_subscription` record.
   The record's `kind` is not used: a client would need the hub's table from kind to family, and a shared entry names no kind.
2. **The routes.**
   New are the own rows of `GET /v1/me/subscriptions`, `GET /v1/me/subscriptions/usage`, both lists of `GET /v1/orgs/{org}/subscriptions` and `GET /v1/device/subscriptions` (`contracts/changes/SUB-PROVIDER.md`).
   So are the subscriptions that served a session (`GET /v1/sessions/{session}`, the session rows of `GET /v1/tasks/{task}/consumption`) and the items of a transfer (`/v1/orgs/{org}/subscription-transfers`), there null for a record that is gone.
   The provider is derived from the kind of the row the hub reads anyway, so no route has a further statement or a lookup per entry.
   It is named for another owner's subscription too; nothing else of the record is.
   `GET /v1/orgs/{org}/costs/value` names it per entry of `subscriptions`, and the settings of that overview per entry of `assignments`, there null for a record that is gone.
   The usage route names it for the subscriptions of both programs, whose use the hub keeps since the section "Amendment of 2026-12-27: every subscription is an equal record".
   It names it a second time per subscription of a person (`people[].subscriptions[]`), so a client that lists a person's subscriptions needs no lookup.
   The subscriptions the decision of a session looked at (`subscriptions.decision` of `GET /v1/sessions/{session}`) name it too, also those the reader sees without a name: the provider says nothing about whose record it is.
   The parts of a category and of its providers in `GET /v1/me/subscriptions/summary` (`sections[].subscriptions[]`, `sections[].groups[].subscriptions[]`) name it too, so nobody needs to join them by key for the provider; the other facts of a part still come from the item with its key.
3. **The agent tool.**
   `subscriptions list` and `subscriptions org` name `provider` per entry and `providers`, the count per provider of exactly the entries listed beside it.
   The counts of `summary` are those of the page's categories, which hold more than one of these lists; the answer says so in `summary_counts`, and a line names its count per provider when it has several.
   The plans that list subscriptions before anything changes name it per entry too: `subscriptions transfer --dry-run` and `subscriptions mailbox --from-kas`.
   So do the subscriptions of `subscriptions summary` and those of `held` in `subscriptions history --preview`, by the hub's item of each.
   So do the results of `subscriptions addresses`, by the `kind` of the record, and those of `subscriptions add-many`, which adds the first program's only.
   `subscriptions mailbox --from-kas` names the subscriptions that do not open here with it in `unverifiable_subscriptions`; the bare IDs of `unverifiable` stay for earlier readers.
4. **The web** names the provider in the line of every subscription of the full list; the count per provider stands in its line of the overview ([ADR-796](796-calm-pages.md) section 13).
   So do the rows of "Who used how much" per subscription and of the counted subscriptions of the AI value overview.
   So do the rows of the organizations' waiting subscriptions (`/subscriptions/orgs`).
   So do the subscriptions that need their owner in the list "Needs a decision" of the home page, and the rows of the progress of "Add several subscriptions".
   `GET /v1/orgs/{org}/quotas` and the section "Model access of the organization" list no subscription of the operator any more: a token file of a platform device is none (ADR-538 §5a).
5. **No default provider** (added on 2026-12-27).
   Every subscription of another owner a caller's sessions may use names the kind of its record inside the hub (`shared.Shared.kind`), and each list derives the provider from it.
   Before, one of the first program named none, and each reader filled it in.
6. **The subscriptions a login or a move could not be compared with** name it too, in `not_compared` of the agent tool and in the note of the web: a login compares only the second program's, and since 2026-12-28 every move compares those of both.

### Not built

- The hub's judgement of an organization's only record by its reported need of a login (the decision "An only record that needs a login" above).
- The reading of the quota per record and the precedence of the first program.

Until the runner's part runs on every device that holds the organization's key, no further record may exist, because of the pending renewal of point 5.
While the switch `org_program_subscriptions` is off, neither a login nor a move creates one.

## Amendment of 2026-12-27: every subscription is an equal record

### Defect

- The central executor read the quota of one second-program record per owner, the one of `/v1/device/credentials`; the hub refused `quota.family` with a record ID.
  A further record of an organization was therefore never measured: its reading and its state stayed empty, and the list called it not measured.
  Since [ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6d no list knows that state any more.
- When the measured record was removed while a further one existed, nothing measured the one that was left.
- The first reading after a login waited for the next round of the task `quota`, for both programs.

### Owner decision (2026-12-27)

- The platform handles the subscriptions of the second program exactly like those of the first program.
- There is no primary subscription: every subscription of an owner is an equal record with its own ID, measured, renewed, used and shown the same way.
  It holds for both programs, a person's own first-program record included.
- Where a rule needs exactly one record for a purpose, that is a use of a record and never a kind of record.

### Built: the measurement

1. `quota.family` names its record with `subscription_id` (`subscriptions.api` 10); the hub keeps the reading, the history and the limits with exactly that record (`agent_hub.subscriptions.store.record_keys`, `history.record_program_reading`).
2. The device the hub elects for the owner measures every record of the owner by its ID with the schedule of the first program's further records (`agent_runner.quota.program_quota`): one that does not answer or open stops no other.
3. A login brings the first reading with it (`agent_runner.quota.after_login`), for both programs: the device the hub names for the owner reads as soon as it knows the record version.
   When its last desired state is older than the owner's first subscription, a central executor fetches the state first.
4. The device the hub elects reads the quota of both programs, by one election and one acceptance rule ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 2 as amended on 2026-12-27).
   A central executor is elected wherever one is eligible, else an online device that already holds the owner's key.

### Built: the use of a subscription and the family of a session

1. The runner named no record for the requests of a second-program session, and the hub kept only records of the first program, so every view of the use left these subscriptions out.
   Now each `usage` item names the record whose credential served its request, also in the relay form ([ADR-103](103-subscription-usage-per-person.md) section 1 as corrected on 2026-12-27).
   The first form of this change named the record of the session's last order instead (`runner.session.served_record`, no longer used), which booked late usage to the subscription the session had moved to.
2. The hub keeps the use of a second-program record its owner's sessions run on, a person's or an organization's (`agent_hub.subscriptions.shared.OWN_RECORD`, `agent_hub.subscriptions.outbox`), and counts it as `own_subscription` or `shared`.
   The use of the time before stays without a record: no stored fact names it.
3. A session row names the provider family of the session's combination, else of its task's ([ADR-791](791-one-model-and-provider-family-per-session.md) as amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md)).
   `hub.session.bound_family` comes from the access kind, whose names are the same for every family, so it said the first program's family for each of them.
   A session bound to DFX access keeps `openrouter`.
   The column and the device state keep their two values: every decision that needs the family reads the combination.

### Built: every subscription of a person takes a use (2026-12-28)

Defect: the hub refused the use of exactly one record per person and program, the one stored first (`403 forbidden`), and the web and the agent tool offered none.
Two people with one subscription each could therefore not lend it, while a second one of the same person could be lent.

1. `PUT /v1/subscriptions/{id}` with `use` takes every subscription of a person, of both programs, the primary one too.
   The record loses its mark in the same transaction (`agent_hub.subscriptions.routes._released`), and no other record gets it.
   Only this write of the owner ends the mark, with a use the owner sealed in the record: the hub still cannot make a subscription serve anybody its owner did not choose.
2. From then on it is a record like every other one: it serves the sessions its use releases it for, the owner's own ones there included, and is measured, limited and renewed by its ID.
   These are the sessions of the organizations the use names, with the pool of an operator those of the organizations the pool serves, and those of an admin's private organization while [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md) is switched on.
   A person's hosted orchestrator is served there as well: its main session in the person's private organization runs on the subscriptions of the first organization by ID in which the person is an active member, its device acts and a verified record can be opened ([ADR-320](320-hosted-orchestrator.md), `agent_hub.models.access.pool_org`).
   It needs neither an admin role nor ADR-1907, and it uses the person's own access only where no organization serves it.
   A session of the owner anywhere else no longer runs on it, unless the use names the own sessions as well (section "Built: the own sessions as a use").
   A repeat of the stored bytes seals no use, so it is `409 version_conflict` while the record has its mark.
   The web saves a release only with at least one place chosen; to serve nobody is the choice "only measure".
   The empty use ("only measure") serves nobody.
   With the preference `auto` an own API key comes before a subscription whose use names organizations alone, and is charged while it is free.
   The order of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (own subscription, own API key, the organization's subscriptions) does not change.
3. The change itself loses nothing: the login stays in the record, the newest reading and the marks of a used-up quota that hold go with it (`agent_hub.subscriptions.store.carry`, `agent_hub.models.limits.carry`).
   A block is not taken over, because every new version of a record ends one.
4. No renewal on a device holds this write back: a claim is for devices alone ([ADR-092](092-full-subscription-login-and-renewal-on-the-device.md) section 2).
   The first form refused the write with `409 conflict` while a claim was younger than 15 minutes.
   No duration was right there: a device may hold an unwritten renewal for longer, which was lost, and a longer wait keeps a person from an own record.
   Instead the device's renewal follows the record: its write without an ID finds no primary record, the owner's list names the record as a further one, and the renewal is written by the ID, only over the login it was made of (`agent_runner.quota.renewal`, step 8).
   A runner from before this does not do so: a renewal under way on it at that moment is lost, and the owner logs in again.
   As with every edit of which the hub cannot tell whether the login stayed, the claim ends with this write; only when the hub elects another device before the renewal is written, that device may ask the provider after 15 minutes, and the owner may have to log in again.
5. A write of the primary record without `use` stays `403 forbidden` there, and the endpoints without an ID (`/v1/me/credentials/{kind}`, a login without an ID) work as before.
   After the change they find no record, and a login through them stores a new one.
   The sync service of the agent tool was such a login until the section "Built: the login of the computer finds its record by its ID": where it ran, it stored the local login of the first program as a new record for the own sessions.
6. Beside point 4 no runner changes: it reads `primary` false and handles the record like a further one it knows since [ADR-090](090-every-subscription-logged-in-centrally.md).
   A web client or a tool from before offers no use for the record and keeps working; a new one at a hub from before gets `403 forbidden` and nothing changes.

The name, the note, the mailbox and the logout by ID of the first program's primary record are built since 2026-12-29 (below).
Still open of the decision, each to be built on its own: the own sessions as a use of any number of records; the limits, readings and needs kept by the owner instead of the record; the primary record of an organization's second program; the word "primary" in the interfaces.

### Built: the clients name the own sessions in a use (2026-12-28)

The own sessions become a use like an organization: the sealed `use.orgs` of a person's record then names the person itself, exactly as the use of an organization's record names that organization.
The clients come first, so that nobody loses such a use once it can be given; the hub, the runner and the choice follow, each on its own.

Defect of the clients from before: they take every ID in `use.orgs` for an organization.
The web form "Use" showed the person as an organization without a name, the card and the lists counted it as one, and a new use with the agent tool dropped it without a word.

1. The web and the agent tool name such a use the own sessions and never list or count the person among the organizations (`orgsOf` and `servesOwn` of `web/src/core/credentials/use.ts`, `shown_use` of `agent_platform.subscriptions`).
2. A save of another choice keeps it.
   In the web only the person's own choice ends it, the box "Your own sessions" or "Only measure"; in the tool only `use --measure`.
   The use `add` and `add-many` set once a login is done keeps it too, when another device chose it meanwhile (`_beside_own`).
3. Neither asks the person for an address key: a release to the person shows the record to nobody else.
4. Nothing gives this use yet: the box is there only for a record that has it, and the tool has no option for it.
   The tool refuses the person's own ID as an organization of `use`, `add` and `add-many` (`invalid_argument`, reason `use`) before it sends anything, because no hub and no runner serves the own sessions by it yet.
   A use without the person is shown and saved as before, and no hub and no runner changes.
5. When a record moves to an organization, this use ends: the client seals the use without the person, and one that named nothing else names the organization (`servedBy` of the web's `transfer.ts`, `agent_platform.orgsubs._seal_use`).
   No session of the organization is the person's own, so a record that named the person alone would serve nobody there.
   Back at the person the use of that organization alone ends as before, also beside the own sessions, which only a client from before leaves in the use of a moved record; the sealed use then names the person alone, and the item the empty use (section "The login of the own sessions moves for both programs (2026-12-29)").
   Such a client seals the use as it is: one of the own sessions alone then serves nobody in the organization until an admin chooses its use.

### Built: the own sessions as a use (2026-12-28)

Defect: only the marked record served the own sessions everywhere.
A person with several subscriptions could not say that a second one serves the own sessions as well, and a record whose use was chosen served them only in the organizations its use names.

1. The own sessions are a use like an organization: the sealed `use.orgs` of a person's record names the person itself, exactly as the use of an organization's record names that organization, and the hub's mirror (`hub.subscription_use`) does the same.
   Any number of a person's records of either program can have it, beside organizations and the pool; no migration and no new form of the record is needed.
2. Such a record serves every session of its owner, in whatever organization, and nobody else's: no reading of the rule for organizations asks for a person's ID, and `agent_hub.subscriptions.shared.own_used` reads the owner's records alone.
   The hosted orchestrator is the exception it is for the marked record: while an organization serves it, it runs on that organization's subscriptions, and only without one on the person's own (`agent_hub.models.access.pooled`).
   The check for a doubled account takes the person's ID for no organization (`agent_hub.subscriptions.accounts`).
3. `PUT /v1/subscriptions/{id}` takes `use.own` true with the write that adds this use.
   `400 request_invalid` at `/use/own` answers it without the owner in `orgs` or for a record of an organization.
   The field exists for the order of deployment: a hub from before refuses it, so it never ends the mark of a record it could not serve afterwards.
4. The marked record goes on serving the own sessions without any choice.
   The access decision takes the best of the marked record and the others (`agent_hub.models.access.best_own`): the one the session runs on while it is free, else the one with more free quota, else the one that is free again first.
   Among each other the others are chosen like the subscriptions of an organization, by the same reads and the same rules.
   A record that is blocked or needs a login bars nothing while another one serves, and the order never passes from the own records to an organization's while one of them is only used up, as before.
   One its owner logged out of needs a login at once, like the marked one, though no device reports it.
5. The order of such a record has the form every runner knows for a further subscription (`shared` with its ID); its limits, readings and needs are kept by its ID.
   The session shows it as the own subscription, and the hold by urgency does not apply to it.
6. A runner that opens such a record announces `subscriptions.own`, and only then the hub lists the owner among `orgs` of its row and orders it (`shared.TAKES_OWN`).
   A session served by the central relay needs the announcement of every central executor that may serve it.
   The runner checks what it checks for an organization: the row names the owner, and the sealed use of a record of exactly that person does (`agent_runner.model.operator.own`).
   A record without a sealed use never serves the own sessions.
7. The web and the agent tool name such a use the own sessions and never list the person among the organizations.
   The form "Use" offers it as a place of every own subscription, and the tool as `use --own`; for the marked record both start from the own sessions as chosen, so its owner adds an organization without losing them.
   A write of the use gives them to the marked record before what the person changed is written onto it, as such a write ends the mark.
   A marked record that leaves its owner out (point 9) serves no own session, so both start from the use it holds, and only the owner's choice gives them.
   Only the person's own choice ends it: in the web the box or "Only measure", in the tool `--no-own` or `--measure`.
   In the tool only `use --own` gives it: the person's own ID as an organization of `use`, `add` or `add-many` stays refused.
   What ends with a move to an organization, the section above says.
8. The placement counts these records as own ones on the devices that open them (`agent_hub.scheduler.reach`), and on every other device judges the session as before.
   They bar the organizations' subscriptions there also where the marked record gives way to one of its account, and the paid DFX access like the marked one, also one its owner logged out of.
9. The marked record and the others ask one thing of the sealed use: it names the owner.
   The runner checks it of the marked one with `operator.serves_owner` (section "The primary record of the first program is one like the second's (2026-12-29)") and of every other one as in point 6.
   The use a client seals with the first name or note of the marked record is no choice of the owner: the mirror does not name it, and the record keeps its mark.
10. The use of such a record in its owner's sessions is free like that of the marked one (12-billing.md section 4), also when its use names organizations or the pool besides.
    The hub books no charge for a session's request that names it (`agent_hub.subscriptions.shared.own_times`), whatever origin the runner reports.
    The use at the time of the request decides, also when its owner changed it before the report arrived.
    For a placed test run the relay reports the origin `own`, which the opened record says (`agent_runner.relay.runs.origin_of`).
11. The choice of a program takes any of these records, not only the marked one, for both programs by the same code.
   A record counts only for the devices whose kind it verifies on, for the choice, the placement and the reviewer alike.
   - A new task and a subagent (`agent_hub.agents.choice`): each verified record is an own subscription of its program, judged by its limits, its reading and its need of a login and counted by its placements.
     It counts only while a device of the workgroup takes such records, and a subagent that needs one goes only to such a device.
     Such a device is judged like the order judges it (`shared.TAKES_OWN`), so none goes to a device behind a relay with an older executor, and on every other device the choice is the one without these records.
   - The Review 2 reviewer (`agent_hub.agents.review_child`): they are asked after the marked record and before the organization's, and serve on the devices of the organization that take them.
     One that is there keeps the organization's away from those devices without the crossing, as the marked one does, and a dead one bars nothing.
   - What the hub names before a reviewer is asked for (`agent_hub.agents.review2_fallback`): a task whose owner uses such a record can start the preferred model once a device of the organization takes it.
   - The hosted orchestrator's choice (`agent_hub.agents.hosted_choice`) compares subscriptions of organizations alone while an organization serves it (point 2); without one these records decide with the marked one.

Order of deployment: an older runner, or a relay with an older executor, is never ordered such a record, and the owner's marked record and the organizations' serve there as before.
An older hub refuses `use.own` and changes nothing.
An older client never sends the field, and a write of it that carries the use along (a new name, a new note) keeps it.
Only a client older than those of the section above shows the person as an organization without a name, and a new use with such a tool ends this use.

This closes "the own sessions as a use of any number of records", which the section "Built: every subscription of a person takes a use (2026-12-28)" names as still open.

### Built: one list and one shape

The owner's order of 2026-12-27: a subscription of the second provider and one of the first are treated the same in every part of the platform, with no path, right, limit, state, text or figure for one and not for the other.
It supersedes every older sentence of this record that states such a difference for the lists, the figures and the routes by ID.

Defect: an organization's list answered two arrays, `subscriptions` and `program_records`, with different fields, and mixed the KAS login into the second one.
A person's own login of the second provider was in the figures alone, with the source `program`, and in no list; it was managed by its kind.

1. **One list.**
   `GET /v1/me/subscriptions` and `GET /v1/orgs/{org}/subscriptions` answer with `list=one` every subscription of the owner in one array, newest change first, each with the same fields (`agent_hub.subscriptions.onelist`, `contracts/changes/PR-3381.md`).
   A value a provider cannot have is null in the same field: `fable_state`, because the second provider has no such week.
   `duplicate` is judged for both kinds since #3378.
2. **No subscription, no row.**
   The organization's KAS login stands in `kas`; the sealed records of both kinds come in one array with `records=sealed`.
3. **The figures.**
   With `list=one` the summary names a caller's own record `record`, whatever its provider: `source` says what the record is to the caller.
4. **The routes by ID** serve a person's own record of the second provider too: its read, its limits, its addresses and its removal.
   A further one is written by its ID too (#3378); the person's primary one is written through `/v1/me/credentials/openai_subscription`, as the first provider's is through its kind.
5. **Older clients and older hubs.**
   Without the parameter every answer is as before, field by field.
   A hub from before refuses the parameter; the agent tool (`agent_platform.sublist`) and the web (`core/subscriptions/onelist.ts`) ask once more without it and map the answer of before, each in one module.
   What the person's own login of the second provider needs is read from the older hub's summary, the one place that names it; while that cannot be read there is no verdict, never "logged in".
   The page shows the list before that summary is there and adds the need when it arrives, and in the tool only `subscriptions list` asks for it, because the older hub may take up to a minute to make it.
   When it fails there, the list comes back without the summary's lines and names the reason.
   Both clients sort by the time the hub stored a record; for the person's own login of the second provider the older hub names it in `GET /v1/me/credentials`.
   Where it names none (that answer fails, or an organization's record comes from a hub that lists the primary one alone), the time the record was signed stands for it, the nearest one known.
   Its removal is refused there in both clients: the older route removes the primary login of the kind whichever one it is, without an ID, a version or an answer that names it, so it could remove a login that replaced the chosen one.
   The page shows no link to its limits there, because the older hub has no such route for it.
   Chosen over a new route, because the rights, the reads and the checks are the same, and over a changed answer, because an older client would lose its fields.
6. **The order.**
   The list has one order for both providers, the newest change first, and no primary one before the others.
   So a second login of one account is marked on the later entry of that order (`same_account_as`).
7. **The switches** stay as they are: while `multi_agent` is off a person's list and routes by ID name no record of the second provider, and its removal works.
8. **A login keeps its owner's words on every path.**
   The device that stores a login over a stored record, an organization's or a person's, keeps its `name`, `note` and `use`, and for the same account its `email`, also when the request names none of them (`program_records.store_login`, `subscriptions.kept_fields`).
   A token pasted in the web keeps the first three (`core/credentials/records.ts`); its own address replaces the stored one, and one that names none is not stored (ADR-1892 section 6e).
   The rule stands where the record is written, not in the request, so an older client that sends no words loses none.
9. **A write says when the login is the stored one.**
   A person's primary record is written by its kind, and there the hub takes every new version for a new login: it ends used-up marks and blocks and needs the address of its account (ADR-1892 section 6e).
   The hub cannot open the record to see that only the name or the note changed, so the owner's client says it with `same_login`, which keeps the stored addresses and needs none, as it states the mirror of a sealed use.
   A false statement keeps limits and addresses of the writer's own subscription only, and a login by a device or a write without the field has the effects of before.
   Chosen over a digest of the account as `account_ref`, because a digest recognises an upload that names its account and never a record a device's login stored.
   A write with `same_login` that names no account leaves the account the last upload named, so the next upload of that account is still the same login (`accounts.login_kept`, #3378).

### Built: the login of the computer finds its record by its ID (2026-12-28)

The agent tool opens the person's own records before it creates one from the login of this computer, and writes into the one of the same token, else of the same address.
Of several of that address with different uses `connect` and `setup-token` write into none, and `sync` only into the login token it keeps up to date (amendment of 2026-12-29, point 5 of "Built: a token entered by hand seals whom it serves").
The name, the note, the use and the mailbox stay.
`connect`, `sync` and `watch` replace a login that is no login token only with `--replace`, as in the primary record; `setup-token`, which a person asks for, replaces the login of the record it finds without it.
It writes only over the record in the state it compared, as every write since "A write replaces exactly the record it read": when that record changed or went meanwhile, it compares again, three times at most, and then ends with `version_conflict`.
A record that names no address gets one with the login, because no subscription is stored without its address ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6e).
It is the address the provider named for the token, else the one the hub keeps beside the record, else the local login's, which may be the one of another account (amendment of 2026-12-29, from Review 2 of #4243).
While the provider refuses the token, the local login's address is not written into such a record any more (amendment of 2026-12-29, from Review 2 of #4350; point 5 of "Built: a token entered by hand seals whom it serves").
Since #4419 it is never written into one, also when the provider names the account without an address (the same point).
Until the login is stored the tool writes over no address the hub keeps: when the address stays, it only adds the missing ones, each request bound to the version and the signature of the record it read.
The write itself then names no address, since one that does ends every stored address and names at most 50 organizations; a refused request leaves the record as it was.
Another address goes with the write of the login itself, so a refused login leaves every stored address as it was.
That write, a write by the kind and a move back to a person bring the address, so the tool stores it for the organizations beyond the first 50 right after it.
What the hub still names due of the record then, whatever kept it from the organization, is `addresses_incomplete` with those organizations; `agent-platform subscriptions addresses` stores them.
This holds below 50 organizations as well, for one whose member key is missing or whose log cannot be read (amendment of 2026-12-29, from Review 1 of #4258).
A move back of several subscriptions names the organizations and the cause for each of them, and the items that failed.
The tool reads the person's organizations before the write and asks for them no more after it, and nothing that fails after a stored write hides that it is stored (amendment of 2026-12-29, from Review 2 of #4258).
The refusal names the fields of the stored result, for a move also the records that moved, and one entry `{id, orgs, cause}` for each cause, in the same form for a single change and a move.
An organization the step before the write had to leave out is compared after the write as well, although that write names no address.
A record whose body names no address is known by the one the hub keeps beside it, and only while it is the record the hub kept that one for.
The list names a version and no signature, so the tool reads the list after the record and the record once more after the list, and compares again from the start when the signature changed.
Of several records of the address the login goes into the one of its own kind, and into a full login, which renews itself, only when no other names the address.
Only the same token settles before the provider is asked that nothing is stored; the address in the local file may belong to another account than the token, so an address is compared once the provider was asked.
The watching tool keeps the provider's answer for its token for an hour, so it still sends no request in every round.
The tool goes through the records the hub lists and those only `own_addresses` names, because the list leaves out a record before its first measurement and one whose account nobody names.
When none holds the login and the account of an own record is not known (it does not open, or nothing names its address), `claude sync` stores nothing (`own_unreadable`), because nobody asked for a second record, and `claude watch` says so once; `claude connect` and `claude setup-token` create one.
It names the records of an unknown account and, when one released to others waits for the login, that one as well (amendment of 2026-12-29, point 5 of "Built: a token entered by hand seals whom it serves").
The answer names the record that holds the login, whom it serves and the command that changes that, because a record that is only measured serves no session.
`status` and `diagnose` judge every own record for the same reason, not the primary one alone.
A login stored by the record's ID, by the person or by a device that answers the person's login, continues the person's tasks that failed for want of an access, as one stored by its kind does ([ADR-079](079-no-approval-as-precondition.md) section 4).
A device's renewal or re-seal continues none.
The write only marks the person, and the hub continues right after the answer those tasks the record serves by its use (`model_retry.after_own_record`); a write that says the login stayed (`same_login`) continues none.

### Built: the need of every login

The owner's order of 2026-12-27: the subscriptions of both programs are treated the same in every part of the platform, without a path, right, limit, state, text or figure for one that the other lacks.

1. Until now only an organization's record of the second program reported what it needs, and only when its renewal was refused or its login ended.
   A person's record reported nothing, and the hub's summary left a stored need out.
2. Now the renewing device reports the need of every record by its ID, for a person and an organization, by the rule of the first program's primary records (`agent_runner.quota.need.judge_primary`).
   The causes are the same four: `token_expiring`, `token_expired`, `token_refused`, `renewal_failed`.
3. Every settled reading of the usage endpoint counts at once.
   After a `401` the login is renewed once before the refusal counts, as the first program's further subscriptions are.
   Only an answer `400` or `401` of the token endpoint, or a `401` of the usage endpoint for the renewed login, counts then.
   A renewal that failed for a passing reason (a network error, a timeout, `429`, `5xx`) reports no need, so the record stays in service, and it is tried again soon; the monitoring counts the time.
   A `403` of the usage endpoint refuses the reading and proves no dead login: for both programs it is shown as not readable, the device names no need, and no record is taken out of service.
   The hub names the refused reading as its own need `unreadable` ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6f), which excludes no record from the choice of an access.
   It keeps the need a `401` showed for the same version and withdraws the one of another version, also after a restart, and it starts no login of the platform itself.
   The renewed and the refused version are kept per record in `runner.login_refusal`: tracked by the record alone, a login that replaced a renewed one was called refused without a renewal of its own.
   A person's own login of the first program with a refresh token is renewed by the same rule, towards a hub that names `subscriptions.primary_renewal`.
   *Amended 2026-12-28:* the device the hub names makes it, as every other renewal: only central executors once one is eligible for the owner ([KONZEPT E-62](../KONZEPT.md#e-62), [E-95](../KONZEPT.md#e-95)), an ordinary runner until then.
   Before, only a central executor renewed this one login, so without one the same person's login of the second program stayed alive and the one of the first program ended at its first `401`; both programs are treated the same everywhere.
   A device that the hub no longer names for the owner still writes the renewal it stored, because the row is the only copy of the new refresh token.
   The device the hub names is an ordinary runner until a central executor measures ([ADR-538](538-a-runner-is-only-hardware.md) step P2), for the logins of both programs, primary and further, a person's and an organization's.
   Until this change a `403` was reported as `token_refused` or `renewal_failed` for a login of the first program.
   Until this change the first program's further subscriptions reported a renewal that failed for a passing reason as `renewal_failed` for up to 24 hours; now both programs follow the one rule (`agent_runner.quota.renewal`, step 5a).
   So `renewal_failed` proves a dead login for either program, and the hub places no session on such a record, like on one with `token_expired` or `token_refused` (`access.LOGIN_CAUSES`).
   A runner from before this change can still report a passing failure of a first-program subscription this way; that record then serves no session until the next settled reading or its next version, at most 24 hours.
4. Only a settled reading of the current version withdraws a need where the device reads the quota, as with the first program.
   So `since` stays through a restart and through a new login the endpoint refuses as well.
5. The summary, the tile "Needs a decision", the agent tool and the web show the stored need of a person's record; it goes before what the hub concludes from a block or an unreadable reading.
   The notification goes to the person, or to every active admin of the organization.
6. The need stays an item of its own beside the reading, which an older hub already accepts.
   So it needs no new `subscriptions.api` level and no migration of the hub.
7. The blocker is always `manual`: the login is a code a person enters at the provider, and the platform does not log it in again by itself yet.
   `mailbox_missing`, `human_check` and `login_failed` name what stops the platform's own login, so they do not occur until it exists.
   *Amended 2026-12-27 (section "Amendment of 2026-12-27: one login for both programs"): the platform logs such a record in again by itself where it holds a mailbox, and the blockers are those of the first program.*

### Not built yet

- Records, routes, contracts, tool and web still carry the mark `primary` and store that record apart; #3322 removes it for both programs, with the migration of the stored records.

## Amendment of 2026-12-27: both programs alike for a person

### Owner order (2026-12-27)

A subscription of the first and one of the second program are treated the same in every part of the platform: no path, right, limit, state, text or figure for one and not for the other.
A technical difference of the providers is hidden behind the same commands, routes and states.
The order supersedes every older sentence that states a difference; this section carries it out for the number of a person's records, for sharing and for duplicate accounts.

### Defect

- A person held one record of the second program; the store, the routes by ID, the device's write, the login by an ID and the move back refused a second one.
- A record of the second program could not name whom it serves: the hub refused `use`, the release rule read the first program's records alone, and a statement of its own released an organization's records by their owner.
- The hub refused a duplicate account (`account_ref`) for the first program only.

### Decision

1. **The number.**
   A person holds up to 200 records of each program (`records.MAX_SUBSCRIPTIONS`), and an organization too.
   The limit counts the primary record for both kinds; an organization that holds 200 further ones beside the primary one keeps them and creates no more.
   A new record written by its ID is never primary, and a removed one is not created again by a login (`records.removed`, by the history row of its deletion, whoever owned the record then).
   This holds for both programs: until this change a login of the first program that was open at the removal stored the record again.
   The elected device renews, seals again and reports the need of every further record of a person as of an organization (`agent_runner.quota.program_renewal`), towards a hub of `subscriptions.api` 11.
2. **One release rule.**
   `shared.released_in` reads the records of both programs in one statement from the mirror `hub.subscription_use`; every caller names the kinds it asks for (`kinds`), and every release names its kind.
   So a session is never offered a record of the other provider, and a caller that forgets the question does not run.
3. **An organization's new record serves its organization.**
   For the second program the triggers `credential_org_use_insert` and `credential_org_use_move` write that mirror when a record becomes an organization's without one, so no path of the hub, an older one included, can forget it; every runner opens such a record without a use.
   A runner from before this change refuses a further record of the first program whose body names no use, so a mirror nobody sealed would order sessions on it that such a runner cannot serve.
   The agent tool, the web and the login of a new record therefore seal the use that names the organization into it (`orgsubs._seal_use`, `transfer.ts` `servedBy`, `subscriptions.new_fields`), and the hub mirrors what they sealed; it mirrors a login only from a runner with `model.program_personal`.
   An older client or runner seals none, and its record stays measured only until an admin names a use, as before.
   A use that names the organization alone is the organization's: the clients take it out again when the record goes back to a person.
   The migration `20261227160000_subscription_org_use` writes it for the stored records of the second program, which served their organization before.
   A stored record of the first program without a mirror stays measured only, as its admin chose.
4. **The runner's own check is the same.**
   `model.operator` judges the sealed use of both programs: a body without `use` serves its owner alone, an empty use nobody, and a person's record another owner's session only while the hub lists it and the use names the organization.
   The relay judges alike (`relay.resolver`).
   The capability `model.program_personal` says that a runner does so; the hub lists a person's released second-program records and sends a login by an ID of a person only to such a device.
5. **One account, one record, at the hub.**
   `account_ref` works for both programs, at the upload and at the measurement (`subscriptions.accounts`), and is compared only with records of the same kind.
   For the second program it is the hex SHA-256 of `openai-account:`, the account ID, `:` and the lower-case address: the members of a team share the account ID, each with a quota of their own.
   Both stand in the login itself, so it costs no request at the provider.
   The comparison of the clients stays for the earlier message and for a login that names no account or address.
   An own login of an account that an organization of its owner holds is skipped for both programs only for another record that serves in its place (`agent_hub.subscriptions.opening`): one the hub's verdict verifies, on a device that opens it.
   A device opens it when it holds the credential key of the record's owner and its runner takes the kind of record: every one of the first program and an organization's primary login always, its further ones with `model.program_records`, a person's released one with `model.program_personal`.
   The access decision, the choice of a program and the placement ask it per device (`yields_on`).
   The model picker and the request of a Review 2 reviewer know no device, so the own login is gone there only when every device of the organization that opens it opens the other record as well (`yields_in`).
   Elsewhere the own login would be skipped for a record that serves nobody there, and its owner's session would have no access.
6. **A move carries the use.**
   The item of a transfer names the mirror of the sealed use (`use`).
   An older client names none: the mirror moves with the record to an organization, and a record of either program that comes back to a person loses it, because the hub cannot tell whether the body still holds that use; the person names it again.
7. **A session gets a person's released record of either program.**
   Whoever gives or counts an access asks the one rule for the session's program, by name and through the operator's pool (`shared.lent` for the second one): the access decision, the placement, the choice of a program, the hosted orchestrator, the request of a Review 2 reviewer, the model picker, and the state and the figure of an organization.
   `Release.needs` names the device feature a record asks for: none for the first program and an organization's primary login, `model.program_records` for its further ones, `model.program_personal` for a person's.
   A runner that announced the last one already gets these records in its device state and opens one the hub orders by its ID, so no message changes; a device without it is never ordered on one.
   The operator's pool reaches a session on a platform device alone, for both programs.
   So whatever says what can start counts a record only the pool releases while such a device is there (`shared.startable`, `Release.only_pooled`): the choice of a program and of the access kind, the hosted orchestrator, the reviewer's request, the model picker, the notice of an outage and the figures by device.
   A list of what exists still shows it.
   The live read of a task that cannot start the preferred Review 2 model at all counts a released record that is verified and that a device opens, as the request does (`review2_fallback._released_to`).
   Before, a session of the second program whose only access was a pooled record had none: the placement and the decision passed the record over, and a session pinned to the program ended with `combination_unavailable`.

### What stays different, and why

- The switch `org_program_subscriptions` still guards the creation of an organization's further records; a person's need no switch.
- The mark `primary` stays with its meaning until its removal for both programs.

## Amendment of 2026-12-27: one login for both programs

### Owner order (2026-12-27)

The subscriptions of both providers have equal rights and there is no difference: the same login commands, options and flows, for a person as for an organization.
The order supersedes every older sentence that gives a login, a mailbox, a registration, a screen or an automatic new login to the first program only, in this record and in these:
[ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), [ADR-100](100-parallel-subscription-logins.md), [ADR-090](090-every-subscription-logged-in-centrally.md) and [ADR-106](106-vnc-when-a-human-is-needed.md).

### Defect

- The second program's login had one form, the manual one: no automatic login, no own mailbox, no registration, no check for humans handed over, no screen, and no place in a batch.
- `subscriptions mailbox` and the login options refused its records (`first_program_only`), and a login was followed with another command than the first program's.
- A record of the second program that lost its login always waited for a person (`blocker` `manual`), and a person's further record was neither renewed nor reported.

### Decision

1. **One command set.**
   `subscriptions add`, `add-many`, `login`, `mailbox`, `check`, `use`, `rename`, `note`, `logout` and `remove` take a record of either program with the same options; `--program` (in a batch `"program": true`) makes the new one a subscription of the second program.
   `subscriptions login --request <id>` follows a login of either program, `--code` sends the first program's code and is refused for the second one's (`login_code`), whose person enters the code at the provider.
   `claude login` and `program login` stay as the logins of a person's own primary record and as aliases of that following.
2. **One automation.**
   `program.login` takes the options of `claude.login`: `mode`, `email`, `account`, `extended`, `vnc`, `mailbox` and the follow-ups `click` and `relay`.
   The runner opens the address its program shows in the login's own sandbox, signs in with a code from the mailbox, registers, hands a check for humans to its owner, enters the one-time code and consents, with the code path of the first program (`login.automation`).
   Its mail counts only from exactly the domains the provider names for its codes, and no link of a mail is opened for it.
3. **The record is written after the login.**
   The request itself carries name, note, address and mailbox, and the device writes them with the login's tokens; the client seals the use once the login is done.
   So no second-program record without a login or an address comes into being by adding one.
   The first program does the same since [ADR-1892](1892-subscriptions-owned-by-an-organization.md) §6e, with the same use after the login.
4. **The own mailbox** is the field `mailbox` of an `openai_subscription` body, in the form and with the meaning of `claude_subscription`; a login and a renewal keep it.
5. **The platform logs both in again by itself.**
   The device that measures the owner logs a record in again with its mailbox, else the owner's single one, when it needs a login, with the same waits after a failure (`quota.own_logins`, `login.unattended`).
   The blockers are those of the first program: `mailbox_missing`, `human_check`, `login_failed`.
   A person's further records of the second program are renewed, judged and reported as an organization's are.
6. **The devices.**
   A runner that takes the options announces `login.program_options`, and the hub names it for the purposes `program_parallel` and `program_screen`, the twins of `subscription_parallel` and `subscription_screen`.
   A plain login goes to every device that announced `login.program`, as before.
7. **Only a person's steps stay with a person, alike for both.**
   A check for humans is never circumvented and a second factor is never answered by the platform: the login is handed to its owner with the address and, for the second program, the code.
8. **One check of a stored login.**
   `credential.check` takes `openai_subscription` with the answers of `claude_subscription`: `done {valid}`, or `failed` with `credential_missing`, `upstream_error` or `upstream_unreachable`.
   The device opens the owner's primary record and sends one `GET` to the usage endpoint, with the headers of the quota poller; it runs no model and uses nothing up.
   A check is no measurement: it reads the status alone and reports no quota, so the quota is still read only by a central executor (rule [E-62](../KONZEPT.md#e-62)), and ADR-1027 already names the check as a path both programs share.
   It renews and writes nothing, because two exchanges with one refresh token would lose the login; an access token that ran out is "not valid" until the central executor renewed it.
   A `403` without the endpoint's own JSON error comes from something in front of it and is `upstream_error`, never "not valid".
   The clients send the kind only to a device of `program_parallel`: `login.program_options` comes with the same release, so it needs no feature token of its own, and an older runner gets no such request (`no_device`, `device_outdated`).
   As for the first program, it checks the primary record only, and the web offers no button for a subscription's check.

### What stays different, and why

- **The page at the provider.**
  The first program shows a code that goes back to the platform, the second one a code that is entered at the provider; `next`, the web and the runbook say which.
- **Device-code login must be allowed once per account.**
  The provider allows a login with a one-time code only after the account's holder, or the administrator of its workspace, switched it on in the provider's security settings (learn.chatgpt.com/docs/auth, read on 2026-12-27).
  The platform cannot do this step: it holds no password of the account and changes no security setting of it.
  Such a login ends with the reason `device_code_off` and goes on with the person.
- **The provider's pages behind the address are recognised by structure**, as the first program's are; a page that is not known hands the login to the person (`unknown_page`).
- Until 2026-12-29 a person's own primary record of the first program was logged in by its owner alone (`manual`); the section "The platform logs every primary record in again" below ended that.

## Amendment of 2026-12-28: one account, one record for both programs

The owner ordered that the login has no difference between the two programs.
The check of point 8 of the amendment of 2026-12-25 and its marks covered the second program only; from here on they hold for both.

1. **After a login of an organization's subscription ended, the client of its admin compares its account** with the organization's other subscriptions of the same program: `subscriptions add`, `login`, `claude login --request` and `program login` of the agent tool (`orgsubs.refuse_same_account`), and "Manage subscriptions" of the web (`refuseSameAccount`).
   A second login of one account is taken back and refused with the ID or the title of the one that stays: a record the login created is removed, one that existed keeps what its owner set and is logged out.
   A record the login created that was changed before it is taken back (its version is no longer the first) is only logged out, not removed.
   Only the compared state is taken back, named by its owner, version and signature: a record written since is compared again, three times at most.
   A hub that knows no removal of one state alone gets the logout instead, which it compares by the version.
2. **The list marks it for both**: `same_account_as` of `subscriptions org`, and the same line on the card of the web.
3. **The comparison is the one of the move** (`_same_account`): the address, and no two different accounts.
   A login of the first program names no account, so its stored address alone tells.
   A login without an address is a duplicate of none and is never refused: `not_compared` names it, and the ones it was not compared with, as `no_address`.
4. **The hub names the record a login wrote** (`subscription_id` of `GET /v1/device-requests/{id}`) for `claude.login` too, once the device wrote it by its ID; the follow-up that carries the code names the one of its root.
   It uses the existing table `hub.request_binding`: no migration.
   An older hub names none for the first program; then the list alone marks the second login.
   A `claude.login` can write one record only, as a `program.login` could already.

No client writes a record of either program before its login (ADR-1892 §6e), so a refused login of a new subscription removes its record, unless it was changed since.
One that existed or was changed, also one an older client wrote first, is left logged out with its owner's words.

### No login of the platform changes a record's account

Review 1 of #3379 found two paths on which the platform could store another account's login over a record of the second program: an automatic login without an ID used the owner's general mailbox although the record had its own, and the platform's own login took the general mailbox where only the former token had named the address.

1. **A login without an ID is the login of the primary record.**
   For the second program the device reads that record and takes its mailbox and its address.
   The first program's primary record holds a setup token and keeps neither ([ADR-090](090-every-subscription-logged-in-centrally.md)), so its automatic login still uses the general mailbox.
2. **The address of a login is the one its token names, else the stored one**, in every place that reads it.
   A renewal and the mark `relogin` keep it as `email` when the next token no longer names it, also over an older stored address.
3. **An unknown account waits for a person.**
   A record that holds or held a login and names no address is never logged in with the general mailbox: the platform's own login ends `mailbox_missing`, an automatic one `credential_missing`.
   Its own mailbox still serves, and so does the general one for a record that never had a login: it has no account to lose.
4. **The result is compared with the record as it stands when it is stored.**
   Another address or another account ID is refused (`token_invalid`) and nothing is written, for the platform's own login and for an automatic one without `email`.
   For the second program this holds also when its program ends only after the person was asked to confirm.
   A person changes the account with a manual login or by naming `email`.
5. **A check for humans waits for the person in every automatic login of the second program**: the clients send `extended` with it.
   `claude login --mode automatic` of the primary record stays without it, because it goes to every device and older ones refuse the field.
6. **The web says before closing that the chosen use is not saved**, while a login of either program still runs, as `then` of the agent tool does (decision 3 of "one login for both programs").

No contract, table or feature token changes.

### A write replaces exactly the record it read

The review of #3783 found that a record deleted and created again under its ID has the version of the former one, so a write compared by the version alone could store a login over it.
It also found that a login was taken back although the record it was compared with had changed meanwhile, and that a login without its ID could go to an older runner although the primary record held a mailbox the client did not know of.

1. **Every write names the signature of the record it read** (`expected_sig`): the logins, renewals and re-seals of a runner, and the changes, uploads and moves of the agent tool and of the web, for a primary record as for every other one.
   The hub compares it with the version, under the lock of the owner's records.
   A signature named where no record is stored is `version_conflict` as well.
2. **A login is taken back only while both records are the compared ones.**
   The write and the removal name the other record too (`compared`), and the hub compares both under the same lock.
   After `version_conflict` the client compares again, as before three times at most.
3. **Of two logins written in the same millisecond the one with the smaller ID is the earlier one**, in the agent tool and in the web alike, so two clients never take back both.
4. **A login that can replace a stored record goes only to a device that takes the options** (`program_parallel`, and `subscription_parallel` for the first program).
   That is every login by the ID of a stored record, for both programs, and every login of the second program without an ID, whatever the client read of the record: another client can store a mailbox after that read, and an older runner stores its login without it.
   A new ID replaces nothing, and its login goes to every device as before.
   The first program's login without an ID stays as it is: its record holds a setup token and no mailbox.
   This replaces the exception of "The plain login" for a primary record without a name, a note and a mailbox.
5. **An older hub** refuses a field it does not know and changes nothing.
   The agent tool and the web then write again without `same_login` and `compared` alone, because the signature protects the record without them.
   They never leave out `expected_sig`, in a write over a stored record by its ID or by its kind and in a move (amendment of 2026-12-29, from Review 2 of #4201 for the tool, #4248 for the web): the version alone cannot tell a record created again under its ID, so the write could replace the login of another account.
   A hub that does not know `expected_sig` stores nothing then, and both end with `signature_hub_outdated`: the hub must be updated first.
   A write by the kind needs it too (from Review 1 of #4243): the hub refuses a record with another ID there, but takes one created again under the same ID and version.
   Only a runner still writes again without `expected_sig` at such a hub, held by the version alone as before (`cache.send_expecting`).
   It keeps that second write (decided on 2026-12-29), because it can meet a hub from before the field (#3715): a way back of the hub starts the image before while the runners stay, and a release that raises the minimum runner version releases its runners first (ADR-1299 section 6).
   Such a hub stores nothing, so without the second write the runner would lose a login or a renewal whose former refresh token the provider no longer takes.
   So at such a hub a person's own logins cannot be changed or logged out until it is updated; a first login, over no stored record, names no signature and is stored as before.
   Before it takes a login back, a client reads the compared record once more there; the moment between that read and the write stays open until the hub is released.
6. **The agent tool repeats a refused write only over a later version of the record it read** (amendment of 2026-12-29, from Review 2 of #4243).
   After `version_conflict` it opens the ID again, and what lies there may be a record created again for another account, which a repeated logout or move would then change.
   A later version is one of a higher version with the same login, or with the same address and no two different accounts, as a renewal leaves it.
   Anything else ends a change as `subscription_replaced` and the item of a move as `failed` with that reason, so the job never moves it later either.
   A login stored by its kind is repeated by the same rule (from Review 2 of #4258): the record's ID alone does not tell one created again, whose new signature the repeated write would name.

### The platform logs every primary record in again (2026-12-29)

The platform logged the primary record of the second program in again by itself, while that of the first program always waited for its owner (`manual`), also where the owner's mailbox was stored.
The owner ordered that no difference between the kinds remains.

1. **One rule for both.**
   The device that measures the owner logs the primary record of the first program in again with the record's own mailbox, else with the owner's single one, with the same waits, blockers and limits as every other record (`quota.subscription.SubscriptionPoller` takes `quota.own_logins`).
   A record whose former account nobody knows is still never logged in with the owner's single mailbox, a check for humans is never answered, and a login of another account is not stored.
2. **The login is a full one.**
   It takes the place of a setup token as well, and is renewed from then on ([ADR-092](092-full-subscription-login-and-renewal-on-the-device.md) section 2).
3. **The write is the one the second program's primary record has**: `PUT /v1/device/credentials/{owner}/{kind}` with `renewal: true` and the `address`, by which the hub tells it from a renewal.
   A hub that does not announce `subscriptions.primary_renewal` refuses it, so towards such a hub the record stays `manual`.
4. **The owner's waiting tasks go on after it**, as after a login of a person ([ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)).

No table, contract or feature token changes.

### The primary record of the first program is one like the second's (2026-12-29)

The runner and the agent tool still treated the primary record of the first program apart: with a name, a note or a use it did not count as the owner's own login, it could hold no mailbox, and its login ignored the one it held.
The owner ordered that no difference between the kinds remains.
This replaces the exceptions for that record in point 1 of "No login of the platform changes a record's account", in its point 5 and in point 4 of "A write replaces exactly the record it read".

1. **It takes a name, a note and a mailbox, and its sealed use says that it serves the owner.**
   A primary record with them is the owner's own login for the own sessions, for either program.
   The hub marks which record is the primary one but cannot open it, so the runner checks the sealed body (`operator.serves_owner`): a record with a use gives its token to the own sessions only when that use names the owner, on the direct path and at the relay (`access_refused` with `sealed_use`).
   Without this check the hub could give the own sessions a subscription its owner only measures or released to an organization.
   The first name or note of a primary record of either program therefore seals the use that names the owner alone, in the body and not in the request, where it would end the mark.
   The agent tool, the web and the login on the device do it only when the record had no name, note or use before; one that had is not given the permission, since it may be measured only.
   *Amended 2026-12-29:* taking the last name and note from such a record of the first program gives no permission either: the agent tool and the web then seal that it serves nobody, which only the owner's choice of a use changes.
   A token of either program entered by hand keeps the use of the record it replaces and never widens it; where a name or a note stands without a use and the own sessions run on the record, it seals the use that names the owner ("Built: a token entered by hand seals whom it serves" below).
   A choice of the use ends that permission together with the mark.
   Without a use a record of the first program with a name or a note is refused: a further one whose owner has not chosen its use looks the same, and no primary one with a name is older than this decision.
   A refused record is still measured and renewed; its owner chooses its use again, which makes it a further one, and logs in anew for the own sessions.
   One of the second program without a use still serves, because primary ones with a name and without a use are in use; this difference ends when no such record is left.
   Each token entered by hand over such a record ends it for that one.
2. **The agent tool changes it by its ID**: `mailbox`, `rename`, `note`, `logout` and `login` take the primary record of either program.
   The write goes to the endpoint of its kind, and an edit that leaves the login alone says so (`same_login`).
3. **A login without an ID takes the record's own mailbox and address**, for both programs by one rule, and keeps its name, note, use and mailbox.
   `claude login` therefore goes only to a device of `subscription_parallel` that also announced `subscriptions.own_words`, as `program login` goes to one of `program_parallel`, and its automatic login waits for the person at a check for humans.
   The purpose alone does not keep an older runner out: that one announces it as well, and stores the login without the name, note, use and mailbox of the record.
4. **`subscriptions login --id` of the first program's primary record names the ID.**
   An older runner refuses that ID, while without it it would store the login without the record's mailbox.
   For the second program the device feature `login.program_options` already leaves such runners out, so its login of a record without own words stays without the ID.
5. **The clients open it with the check of the whole contract.**
   The agent tool and the web admitted for it only the form of a pasted token; a name or a mailbox would have made it unverifiable there and held up the rotation of the owner's credential key.
   `credentials list` shows the address, the origin and the expiry of either program's login, as the web does; of the second one's it named the expiry alone.

6. **The first name or note waits for the devices.**
   An older runner takes the first program's primary record with a name, a note or a use for a further one, so the own sessions there would find no access.
   The agent tool and the web therefore refuse the first name or note of that record while an active device of the owner, online or not, lacks `subscriptions.own_words` (`own_words_device_outdated`); nothing is written.
   No runner misread the second program's record, so it is not asked for that one; the refusal ends by itself once the devices are updated.

What stays different follows from the provider alone: a pasted setup token names no account, so the login without an ID needs `--email` for it.

The feature token `subscriptions.own_words` is new; no table and no schema changes.

### The login of the own sessions moves for both programs (2026-12-29)

The card on "Manage subscriptions" offered for the first program's primary record its use alone, and the hub, the agent tool and the web refused to move that record to an organization.
The owner ordered that no difference between the kinds remains.

1. **The card has every action for either program**: log in, name and note, use, mailbox, log out, move and remove, beside the link "Model access".
   The web writes the primary record by its kind and says `same_login` when the login stayed, as the agent tool does (`onelist.writePrimary`).
2. **A job moves the primary record of either program, and back** (`orgowned.MOVABLE`).
   At an organization a record of the first program is a further one, because an organization holds a primary record of the second program alone (`records.ORG_PRIMARY_KINDS`, the constraint `credential_org_check`).
   Back at the person a record of either program is the login of the own sessions again while the person holds none of its kind, else a further one.
   The first program's came back as a further one before, so a move there and back took the login away from the own sessions.
   A record with a name or a note comes back with the use that names the person alone in place of the organization's (point 1 of the section above); its item names the empty use, so it can become the primary one.
   One that stays a further one gets no such permission: beside a primary record of its kind, and for the first program while a device lacks `subscriptions.own_words`.
   Its item names no use, so the hub keeps it a further one even when that primary record went away or the device was updated meanwhile; else it would be the login of the own sessions without the permission.
   Its sealed body then names nobody, as its item does; otherwise the next name would send the sealed use and release it to the own sessions, which its person never chose.
   The clients ask the hub for the primary record of the kind, and for the devices, right before they seal it (`_stays_further`, `staysFurther`).
   On the way there that use becomes the one that names the organization, else the record would serve nobody there.
   A record set to measure only stays a further one as well: its item names no use, because its sealed use would refuse the own sessions.
   A record whose item names the pool, an organization or the person stays a further one all the same: a chosen use ends the mark, and with the mark it would be taken from those it serves (`orgowned._returns_further`).
   In doubt it is a further one too, when the item names no use, as an older client's.
   A device of the person that has not announced `subscriptions.own_words` counts only where its runner misreads the record: a primary record of the first program with a name, a note or a use, which it takes for a further one.
   The hub cannot read the sealed body, so the client says whether it holds one of them (`own_words`).
   Without the word an outdated device counts for both programs, as before: an older client names the empty use of a record that is only measured as well, and an older runner would give that login to the own sessions.
   No runner misread the second program's record, so its devices are not asked when the client says the word; before, an outdated device took either program's login away from the own sessions.
   No runner serves the own sessions from a further record yet, so the answer names it when they have no login of the kind afterwards (`own_sessions` false), and the web and the agent tool tell the person.
   The marks of a used-up quota and the newest reading that the hub keeps under the owner of a primary record go with it: to its ID when it leaves (`store.carry`), back to the owner when it returns as the primary one (`store.carry_back`).
   Without them the organization's sessions were placed on a used-up login.
   So does the limit a runner from before ADR-818 reported for the owner (`limits.carry_reported`): it becomes a mark under the record's ID, and the owner's ends.
   A move after which the record serves someone new continues the tasks that wait for an access and that it then serves, as a login or a wider use does (`store.serves`); a repeat of the item continues none.
3. **An open login holds the move up for either program** (`409 conflict`, `in_use`).
   A login that is still running could write after the move and give the former owner a second record of the account.
   For the second program the trigger `subscription_transfer_item_login_open` refuses the item; for the first one the hub asks the same question under the same locks (`orgowned._login_open`), so no migration is needed.
   A set-back hub does not ask it, and it moves no primary record of the first program either.
   A claimed renewal holds the move up in the same way, for either program and in both directions, while its device may still write (`claims.outstanding`, [ADR-092](092-full-subscription-login-and-renewal-on-the-device.md) section 2).
   A renewal after a refused token comes hours before the expiry, so point 4 does not see it; its device would hold the one refresh token the provider still takes and could store it nowhere after the move.
   The item asks it under the owners' locks, which a claim takes as well; the start does not, since it moves nothing.
   Only the claim of a device that may still write for the owner counts, and a stored renewal ends the older ones of other devices, so a lost device does not hold the move for 7 days.
4. **The wait for a renewal follows the login, not the program.**
   A login with a refresh token whose access token is renewed within `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` is not moved, by the agent tool and the web; before, a full login of the first program moved right before its renewal and could end with a used refresh token.
5. **A check of a record holds only where it was made for.**
   A record can be verified for platform devices and not for the devices of an organization, because the organizations whose log a device reads differ (`verdict.where`).
   The placement judged that per kind of device already; the choice of a program, the hosted orchestrator and the attempts after a login (`agents.choice.Access.where`, `agents.hosted_choice`, `sessions.model_kinds`) now ask the same question, for both programs.
   So an access that only a device of another kind could open starts no attempt, and one that is valid on a device that is there is not passed over.
   The request of a Review 2 reviewer asks it as well (`review_child._verified`, `review2_fallback._released_to`): only the second program's subscriptions are judged before their reviewer exists, so one that verifies on the organization's own devices alone led to the fallback, while a first-program reviewer reached such a record.
   The model picker, the figures of the shared subscriptions and the substitutes of an own login judge both programs once with the verified platform state, in the same way, and stay as they are.
6. **A logout is no login.**
   The write by kind took every new version that did not say `same_login` for a login, so a logout of the primary record continued the owner's waiting tasks and ended the used-up marks.
   The clients now say `logout`, and the hub does neither, for both programs.
   The write by ID takes the same word since the amendment "Both programs alike where work starts" of 2026-12-29: a logout there continues no waiting task of the owner or the organization, for both programs, and it ends no used-up mark, as before.
   No device writes a logout, so the runner sends no such word.
   Since the same amendment the hub also keeps which version ended the login, so nothing takes it for one later (its point 3).
   A hub from before does not know the word and is asked again without it, so the logout still brings the account's address.
7. **"Model access" logs in only where the record keeps its own.**
   Its login names no record, so for either program it is offered on, and sent to, only a device that keeps the mailbox, the name and the note of the one it replaces (`primaryLoginDevices`, `primaryDevice`, both by `KEEPS_RECORD`: for the first program `subscription_parallel` with `subscriptions.own_words`, as `claude login` of the agent tool).
   When the hub prefers an older device, the first online one in the hub's order that qualifies is preselected.
   The automatic login of the first program waits for the person at a check for humans, as the second one's.
   A login keeps the record's sealed use, and no runner gives the own sessions a login whose use leaves them out.
   The same holds for a record of the first program with a name or a note and without a use.
   So the agent tool (`own_sessions` false with `next`) and "Model access" say after such a login that the use must be chosen again, for both programs.

What stays different: `--program` is the short form for the second program's own login, `--id` names a subscription of either one.
A hub from before answers the move of the first program's primary record with `400 request_invalid`, and nothing moves.

No feature token changes; the new fields are `logout` (`contracts/changes/SUBSCRIPTION-LOGOUT-SAID.md`, by ID `contracts/changes/SUBSCRIPTION-LOGOUT-BY-ID-SAID.md`), `own_words` with the answer `own_sessions` (`contracts/changes/SUBSCRIPTION-WAY-BACK-SAID.md`), and `renewed` (`contracts/changes/SUBSCRIPTION-RENEWAL-SAID.md`).
The migration `20261229033535_access_limit_without_session` lets a limit name no session.

### Built: a token entered by hand seals whom it serves (2026-12-29)

After a token was entered by hand, a second read decided what the answer said of the login, so a failed read or another login that took its place at once made it wrong.
The answer also named the subscription, its use and the command that changes it for the first program alone.

1. **The answer comes from the body that was sealed.**
   The write that the hub stored, the last one after `version_conflict`, says whom the login serves, also when only an address is still due (`credentials.Told` of the agent tool, `storeCredential` of the web).
   A failed read of the records after a save leaves the web's notice in place.
2. **One answer for both programs.**
   It names the record, its address and `use` with the command that changes it, or `own_sessions` false with what the person does then.
   The first program's `claude connect`, `claude sync` and `claude setup-token` give the same one.
3. **A record with a name or a note that serves the own sessions says so with a use after such a write.**
   Only there a missing use means something else for each program (`operator.serves_owner`).
   Where the own sessions run on the record, the agent tool and the web seal the use that names the person alone.
   Where they do not, the record stays without a use.
   A sealed nobody is a choice of its owner, which a move to an organization keeps; a record without a use serves the organization it moves to.
   So a record of either program serves the organization after a token by hand and a move, and only one its owner set to nobody stays measured only.
   `claude connect`, `claude sync` and `claude watch` write by the same rule.
   So nobody's use changes, and the runner and the hub read stored records as before.
   Every runner takes such a body: an older one takes the first program's record with a name for a further one already, with or without a use, and none misreads the second program's.
4. **A record without a name, a note and a use stays without a use.**
   It serves the own sessions for both programs and at every runner.
   With a use a runner without `subscriptions.own_words` would take the first program's record for a further one, and the own sessions would lose the login there.
5. **Without a primary record a token goes into the person's own further record of the same account, for both programs.**
   The agent tool writes that record by its ID (`agent_platform.ownlogins`), and the answer names it with whom it serves.
   It is the one of the same token, else one of the same address and the same account ID, else one of the same address alone, where a side names no account ID.
   Of several, one with the same kind of login comes first, and a full login, which renews itself, comes last; among equal ones the one that serves nobody else comes first.
   *Amended 2026-12-29 (Review 2 of #4309):* the order of the list could give the pool the login of another account of the same address.
   So the address alone counts only while all the records it finds name the same account ID, or none, and have the same use.
   Where exactly one side names an account ID, it counts only for a record that serves neither the pool nor an organization.
   While the account of any own record is not known, it counts for no such released record either, because the unknown one may be the record of the token.
   Else no further record is written and the token becomes the primary login, so nobody gets a login their record did not hold.
   A token without an account ID still goes into the single record of its address that names none either, whomever that one serves, while the account of every own record is known.
   `claude connect` and `claude setup-token` compare by the same rule: with several records of different uses they store a primary login, where they wrote into the first of them or kept its setup token.
   `claude sync` and `claude watch` store no primary login then, because nobody asked for one: they store nothing and say so once (`own_ambiguous`).
   They go on where the login they keep up to date is plain: when the records of the address that hold a login token have one use, the new one goes into them.
   This gives the token to nobody new, because whom that record serves holds the login of this address already, by the same command; two of them with different uses leave it open.
   *Amended 2026-12-29 (Review 1 of #4321):* a released login token went stale as soon as a setup token or a full login without a known address stood beside it.
   So for `claude sync` and `claude watch` a record that opens and holds another kind of login does not count as one of an unknown account when the record of the address holds a login token.
   This gives the token to nobody new for the same reason, and beside such a record of a known address the login token was renewed before.
   A record that does not open and a login token without a known address still count, and then nothing goes into a released record by the address alone.
   Every record of an unknown account still counts against a first primary login nobody asked for, and against a released record that holds another kind of login, also with `--replace`.
   The commands a person asks for keep the rule above, for both programs.
   While a released login token waits, `claude watch` names it and the records of an unknown account by their IDs, with the commands that log one of these in again or remove it.
   It does not advise `claude connect` then, because `claude sync` would write into the new primary record from then on and the released one would stay stale.
   *Amended 2026-12-29 (Review 2 of #4350):* the address must be proven to be the one of this very token before it finds a record.
   When the keychain held the login of another account than the local file named and the provider refused the profile, the file's address led that login into a released record, and others ran on it.
   Now the proof is the provider's word for the account and the address of the token, the address the token itself names, or the one a person typed with it (`--email`).
   The address of the local file is none, also beside an account the provider named without an address.
   Without the proof only the same token, or the account ID the token names, finds a record.
   This holds for a record that serves nobody else too: it would keep its address, name the wrong account and give the login to others once its owner releases it.
   `claude sync` and `claude watch` then store nothing while the person has further records and no primary one (`own_unproven`), and say once which record waits and what helps.
   They ask the provider again as for every other wait, so a short refusal ends by itself.
   `claude connect` creates the primary record then, which the hub releases to nobody but the person's own sessions.
   The primary record still follows the login of this computer, and while the provider refuses the profile its address is the local file's until the next renewal of the token names it.
   *Amended 2026-12-29 (Review 2 of #4375, #4419):* such an address could still be stored on a further record.
   The provider named the account of the token without an address, the record held the same token and named no address, and it got the one of the local file.
   The next verified login of that address then found the record by it and took the place of another account's login, and whom the record serves ran on it.
   Now an address is written into a further record only when the provider or the token names it for this very token, the hub keeps it beside the record, or a person typed it with the token.
   `ownlogins.into` holds the rule for every caller and both programs; a write that would add only another address stores nothing (`unchanged`).
   A primary record without an address gets none from the local file with the token it holds already either.
   What is not told apart is an address that stands in a record already:
   - A record that got the local file's address before #4419, and a primary record that a new login stored with it and that its owner released later, look like every other one: neither the sealed body nor the list of the hub says where an address comes from.
   - The harm needs all of this: the keychain and the local file of one computer named different accounts when the record was written, the provider named no address for that token, and a verified login of the other account is stored while the person has no primary record.
   - That login may come from any computer of the person, also as a setup token typed with its address (`--email`): own records are read for the whole account and found by the address alone.
   - Then that person's own other login takes the place of the first one in that record, and whom the record serves runs on it; no login of anybody else is reached.
   - A login of the subscription by its ID (`agent-platform subscriptions login --id <id>`) stores the address of its account and ends the state.
   *Amended 2026-12-29 (Review 2 of #4350):* several records of the address with a login token and the same use all get the new one, from `claude sync`, `claude watch` and `claude connect`.
   One alone was renewed, and the next `claude sync` found the token there and left the others stale for ever.
   All of them are written, instead of one being named as stale, because the hub refuses an account twice for a primary record alone and whom they serve is the same.
   Each is written only in the state that was compared; one that changed meanwhile or was refused is named in `waiting` and written by the next `claude sync`, and one its owner logged out stays out.
   A token entered by hand goes into one record, because each such token is a login of its own.
   Its name, note, use and mailbox stay as they are, and one without a use stays without, because only its owner releases a further record.
   Only the state that was compared is written; when it changed, the records are compared again, three times at most.
   Without such a record the token becomes a new primary one, also when the account of an own record is not known, because a person asked for it.
   An organization's record is never written this way.
   The hub refuses an account that already is an organization's (`subscription_duplicate_account`) at the write of a primary record alone, for both programs.
   A further record is no such duplicate, since it never comes first in the selection.
6. **The answer names a login that renewed itself and was replaced.**
   The token takes the place of a full login with its refresh token, so the record does not renew itself any more, and nothing said so.
   The answer has `replaced` with the kind of that login, `oauth_login`, for both programs, for a primary and a further record, and also when only an address is still due.
   It comes from the body the stored write replaced, so nothing is read for it; a login that had lost its refresh token before is not named.
   The web says the same after a token was saved (`StoredCredential.replacedLogin`), and what is written stays as in the points above.
7. **When the use of a further record leaves the own sessions out, the next step names what gives them a login.**
   The answer has `own_sessions` false beside the `use`, and `next` names `claude login` and `program login` before the command that releases the record to an organization.
   That command cannot name the own sessions, and "My subscriptions" offers them only for a record whose use names them already.
   A login without an ID finds no primary record then and stores one, which serves them.
   *Amended 2026-12-29:* since the own sessions are a use, the command gives them with `--own`, so `next` names that instead of another login.
   It names every release to keep beside it, because a use is stored as a whole.
   For the same reason `subscriptions list` and the overview of the web show a primary record as `own_sessions` only when it serves them and nobody else, or names no use; every other one shows whom its use names.

What stays different: the first program's token names no account ID, so its address alone decides; the second program's names both.
So a single released record of the address takes the first program's token while every own account is known, and the second program's only when it names the same account ID, or when neither side names one and every own account is known.
Only the first program has `claude sync` and `claude watch`; the devices renew the second program's logins themselves.
The web writes the primary record of either program and looks for no further one.

## What remains before the preferred model applies

- The acceptance run of the pinned second program passes and records it in `images/atk-gate.json`, and the same change regenerates `src/agent_hub/agents/acceptance.json`.
- The release with that record reaches the hub and the devices, whose goldens then announce the program.
- Every device the hub gives gate work takes the hub's decision ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2 as amended on 2026-12-22, `policy.gates_take_decision` with `policy.GATE_WORK_MINIMUM` at 7, `agent_hub.automerge.rules.policy.in_effect`).
  This holds since #2104 (amendment of 2026-12-22 below); without it the hub names the base's `review2_model`.
- The organization holds its subscription of the family that serves `gpt-6.3-astra` (an admin runs `agent-platform program login --org <org_id>` once, or moves an own login there with `agent-platform subscriptions transfer --org <org_id> --program`, amendment of 2026-12-23), or the task owner an own record of it.

## Consequences

- While the program is not accepted, Review 2 into `develop` requires `claude-fable-5-2` exactly as before, and nothing else changes for `staging`, `main`, Review 1, task defaults or other repositories.
- The release that accepts the program makes every gate require `gpt-6.3-astra`, and the reviewer of a first-program task runs on the second program, without an operator step.
- A Review 2 of the wrong model, of mixed models or without a model never counts, and its refusal names the model to run.

## Amendment of 2026-12-27: Review 2 of a task of the second program

Since [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 5 the hub gives ordinary tasks the second program, so a task's own program may be the one of the preferred Review 2 model.

- A subagent of a task of the second program runs the model its request names, else the one of its owner's setting for subagents, else its task's, as in the first program; a model the family does not list is passed over, and without any the family's default applies.
  The registration answer (`child_program`, `child_model`) and the device state name the same model.
- A reviewer of the preferred model of such a task is an ordinary child on the task's combination: it needs no own one and may stay beside its parent.
- It falls back to the base's `review2_model` for the reasons `credential`, `quota` and `start_failed`, judged for the access kind its task keeps.
  `no_device` cannot hold: the program runs where its task does.
  *Amended 2026-12-29 (section "Amendment of 2026-12-29: what still told the two kinds apart", point 1): it holds when no device that could start the reviewer opens its subscription.*
- The task's pin does not allow the base's model, so on a fallback, or when the reviewer asks for the base's `review2_model` itself, the child gets its own combination of the first program (`hub.session_combination`).
  Its access kind is the task's: an own API key only while the owner holds one, else a subscription under the crossing rule of the access decision; never DFX access.
- In a test workgroup ([ADR-112](112-test-workgroup-vm-per-task.md)) such a task gets no reviewer of the first program: all its sessions share one VM, which holds the sessions of one program ([ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
  The `subagent.request` is denied with `model_not_allowed`, no child exists and no fallback is recorded.
  A reviewer of the preferred model runs there again as soon as the task's access is usable.
- Every gate counts that Review 2 as for a first-program task, because the fallback is recorded for the task (decision 4 of the amendment of 2026-12-23).
- The next attempt of a reviewer on the task's own combination is an ordinary attempt: its access is not judged again before it starts.
  When it gets none, it fails, and the parent's next request falls back with `start_failed`.
  *Amended 2026-12-29 (the same section, point 1): its access and its devices are judged again like those of any reviewer, and without an access it falls back at once.*

## Amendment of 2026-12-29: what still told the two kinds apart

### Owner order (2026-12-27)

The subscriptions of both providers have equal rights and there is no difference between them.
The primary records are alike since the sections above; this one closes what was left.

### Defect

- A reviewer on its task's own preferred program was placed without the devices that open its subscription, and so was a reviewer of the first program beside a task of the second: the least loaded device could be one where the access is refused.
- A running session of the first program did not notice that its owner's login was deleted and created again at the same version, because its provisioning named no record.
- A device handed an unsent renewal of a further login of the first program to the central executor and kept one of the second.
- A token of the first program could not be entered by hand, neither in the web nor in the agent tool's `credentials set-subscription`.
- A login request of the first program that named the primary record could write another one that took its place, and one without a name was bound to no record.

### Decision

1. **A reviewer keeps its devices.**
   Whether a reviewer stores a combination of its own and where it may start are two answers (`review_child.Kept`).
   A reviewer on its task's program stores none and is placed only on a device that opens its access, at its request and at every retry; it may still run beside its parent when that device opens it.
   A reviewer of the first program beside a task of another one names the devices of its subscription as well (`review_child.opened`).
   Since then the records of both programs are judged before their reviewer exists, each per kind of device (`review_child._verified`).
   The kinds are those of every session device of the organization, also of one that lacks the program: a login that works only there gives the reason `no_device`, and one that works on none gives `credential`.
   A login of the operator's pool alone is the exception: it is judged as on a platform device, so in an organization without one it gives `no_device` as well.
   While none is usable it names no device, because the base's model is the last one a review has: it starts, and its access decision says what it waits for.
   One on an API key keeps that key at every retry.
   In a test workgroup a retry never falls back to the first program, as a request does not: without an access or a device the reviewer ends, and the parent's next request is judged anew.
2. **A provisioning names its record.**
   For every program and access kind the stamp of a session names the record it was opened from (`model.access.Stamp.record`), so a login created again at the same version is a new provisioning.
   The holder a session's row keeps names it too (`owner:<owner>:<record>`); a row of a release before, without the record, counts as the owner's record until the guest took the next delivery.
3. **A renewal of the second program is handed over too.**
   It goes to a central executor that announced `central.program_renewal`; while none did, `handed` is `false` and the device writes the renewal itself as before ([ADR-538](538-a-runner-is-only-hardware.md) section 7 step P2).
   Since pull request #4294 the row at the hub keeps the kind it was handed over with, and a hand-over of either program names the login it belongs to.
4. **A token of either program is entered by hand.**
   The one of the first names no account, so its address is required, and no expiry, so none is taken.
   The answer and what is sealed are the same for both ("Built: a token entered by hand seals whom it serves").
5. **A login writes one record.**
   A login request of either program that names a record writes no other one (`requests.store.login_record`), and one without a name is bound to the record its first write stored (`bind_record`).

### What stays, and why

- Older runners keep working: one without `central.program_renewal` gets no renewal of the second program.

## Amendment of 2026-12-21: the runner passes the reviewer request on to the hub

The runner's check of `subagent.request` (step 7) admitted only models of its packaged catalog, the first program's, so the request of decision 4 failed on the device with `model_not_allowed`.
The truth stays with the hub ([KONZEPT E-76](../KONZEPT.md#e-76), [ADR-820](820-a-device-decides-nothing.md)): a request with the profile `review` whose model that catalog does not list passes the runner with its syntax checked only; every other request keeps the catalog check.
The hub decides it in check H4b: the reviewer of decision 4 as before, a pinned task's refusals unchanged, and for a task without a pin (or with `multi_agent` off) a model its catalog does not offer is `rejected` `model_not_allowed`.

## Amendment of 2026-12-21: the reviewer never starts on its parent's device

Ended by the amendment "Both programs alike where work starts" of 2026-12-29 below; the text stays as the record of that time.

Decision 4 placed the reviewer on any device that announces the program's runtime, the parent's device included.
The parent's runner starts a child it keeps before any device state lists it, from the registration answer, which names no program; so the reviewer ran the first program on its model and was refused (`model_not_served`).

- A child with its own combination never goes to its parent's device (`agent_hub.operations.placement.device_for`): not in the one order of rule E-92 ([ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)).
  It also does not stay there for a task whose children otherwise stay with their parent - a test workgroup (ADR-112) or a task that holds a dedicated Mac (ADR-325) - or for a parent whose runner takes no remote child.
- It goes only to another device that announces the program's runtime and `capacity.move`; that device's runner starts it from its device state entry, which names the program and the model.
- Without another device that runs the program, and for a task or parent of the first point, the `subagent.request` is denied with `model_not_allowed`; with another device that runs it but none that can take it now (no `capacity.move` or no room) it is denied with `workvm_unavailable`, and such a child never waits without a device.
  Since the amendment of 2026-12-26 it waits for such a device.
  In either case no child exists; it never runs on the wrong program, and the merge waits for a Review 2 of the preferred model (decision 9).
- The rule is a deviation from rule E-92 (ADR-1774 section 1 points 2 and 3), recorded as gap (d) of V5 in [ADR-1774 section 5](1774-every-vm-is-self-contained-and-placed-independently.md#5-implementation-gaps-built-state-at-develop-0e570ae); the owner decides it.
  It can be lifted once the registration answer names the child's program under a feature the runner announces and the runner starts the child with it.
  The answer names it since [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6 (`child_program`, runner feature `child.program`): an ordinary child of a task of the second program and a child whose program the hub chose stay beside their parent on such a runner.
  The rule above held for the reviewer alone until 2026-12-29.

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

- Closed by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6 (`child_program`) - found by reading, without a test: the program missing from the registration answer also reaches every subagent of a task pinned to the second program that starts on its parent's device, which starts without its program as well.
- The test `tests/platform/hub/models/test_review_2_second_program_path.py` runs one Review 2 from the session's request to the merge gates.
  It covers the runner's formal check, the hub's registration and the reviewer's own combination, the placement on another device that runs the program, and that device's state as the runner's parser reads it.
  It goes on with the hub's record of the model, the A38 record check and the decision of both merge gates; a second test denies the reviewer of a task that holds a dedicated Mac.
- It runs under the simulated released state of [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2: it forces `policy.gates_take_decision` True, which was False on develop then and is the release's own value since #2104 (amendment of 2026-12-22 "the preferred model takes effect once the gates are central").
- The test sets the registration fields `child_model` and `child_profile` itself (the runner's `register.build` does not run), and it builds the order of the runner's model choice from the hub's row; `ordered.model_of` returns the program's model without reading that order, so the step proves that the program and the model reach the runner's parser, not a check of the ordered access.
- The device's start of the child (`agent_runner.subagents.remote`), the opening of the owner's record on the device (`agent_runner.model.ordered`) and the guest's start of the second program are not part of it.

## Amendment of 2026-12-22: the preferred model takes effect once the gates are central

This follows the owner's decision of 2026-12-21 that Review 2 of pull requests into `develop` names `gpt-6.3-astra` instead of `claude-fable-5-2`, and [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), amendment of 2026-12-22.

- The release accepts `codex-app-server`, and every device the hub gives gate work takes the hub's decision (`policy.gates_take_decision` with `policy.GATE_WORK_MINIMUM` at 7), so the hub decides `gpt-6.3-astra` for `develop`.
  The hub's merge gates, the device state's `review2_models`, the coordinator, the answer of `github.get_pull_request` and the reviewer of the accepted program (decision 4) take it.
- `GATE_WORK_MINIMUM` was 6 in the first change of #2081; the second change (#2104), after #1939, added the hub's refusals of gate work to a runner below 7 (check H3e and the `ready` order of auto-merge) and raised it to 7 in the same change.
- The hub's minimum runner version stays 6: a runner of version 6 keeps the base's own model in its code, but the hub gives it no Ready and no merge to judge; its `github.update_pull_request` is refused `runner_outdated` and its VM work goes on (ADR-1932, amendment of 2026-12-22 point 3).
  A runner of version 7 to 16 still has its own Ready rule, which takes `review2_models`; a runner of version 17 or later decides no Ready at all (#1939).
- Open pull requests whose counted Review 2 names `claude-fable-5-2` are brought to a new Review 2 of `gpt-6.3-astra` by the path of decision 8 (amendment "the platform brings such a head to a new Review 2"), once per pull request and head after the release.
- It takes effect because the Ready rule has left the runner (#1939) and the refusals are wired into their real paths.
  `tests/platform/hub/automerge/rules/test_review2_gates_central.py`, a test of the light check `platform-pr-check`, pins the base's model while `GATE_WORK_MINIMUM` is below 7 and holds the strict half with it at 7: it fails when a runner module decides Ready again or a refusal is no longer wired into its real path.
- The test of the path tested end to end still forces `policy.gates_take_decision` True, the release's own value, so the path does not depend on it.

## Amendment of 2026-12-29: both programs alike where work starts

This follows the owner's order that no difference between the kinds of subscription remains.
Four places on the hub still gave one program less than the other.

1. **A reviewer of either program may start on its parent's device.**
   The parent's device is a candidate like any other, in the one order of rule E-92, for a reviewer of its own program as for every child ([ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)).
   It takes the child while its runner starts a child on the program the registration answer names (`child.program`), it announces that program's runtime and what the access needs, and it opens the access (`agent_hub.operations.placement.parent_starts`).
   - From an older runner the reviewer goes to another device, waits for one or falls back, as before.
   - A task that holds a dedicated Mac has its reviewer on that Mac under the same conditions.
   - A test workgroup still has no reviewer of another program than its task's: its sessions share one VM, for both programs.
   - A reviewer that waits, and the next attempt of a failed one, also counts the parent's device once its runner takes a child placed later (`subagent.beside`); `no_device` means that neither that device nor another one could ever start it.
     A parent's runner that announced `subagent.beside` but not `child.program` counts there too: it cannot start the reviewer from the registration answer, but it can later from its entry of the device state, which names the program.
     So the request waits instead of falling back while another device runs the program and none has room now; where no other device runs it, the request falls back with `no_device` at once.
   - Reason: the deviation stood only because the registration answer named no program, and it has named one since [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6.
2. **A task without any access goes on with a login of either program.**
   While nobody has an access the hub gives a new task the first program, so only a login of that one continued it.
   Now a login of either one does, and the next attempt chooses program and role model again; what a person chose stays.
   The same holds for a hosted orchestrator, which has no pin while the hub gave it the first program.
   The rules are the amendment of 2026-12-29 of ADR-1027 (pull request #4288).
3. **A logout by ID continues no task.**
   A write by ID that says `logout` stores the logged-out record and starts nothing, as the write by kind does; without the word it is a login, so an older client keeps working.
   The agent tool and the web say it and repeat the write without it when an older hub refuses the field.
   No runner writes a logout.
   A logout stores a newer version of the record, so a session created before it that reported its missing access after it took the logout for a login, and so did an attempt that still waited.
   The hub now keeps the version that ended the login (`hub.credential.ended_version`), written by kind and by ID, and leaves the record out wherever it asks which login a task can continue with: the owner's own, one released to its organization and one that serves a hosted orchestrator.
   A new name, a renewal, a new key and a move to another owner carry the mark, and a login ends it.
   The column is null for every record stored before, so every stored subscription counts as before; a logout from then, or one an older hub or an older client stored, stays unknown until the next one.
   While both versions of the hub run, a new name the older one stores after a logout lets the mark lapse.
   The mark decides what continues a task and which records take part when the hub chooses the program of a task, at its creation and again before its next attempt.
   For the access of a session an own subscription its owner logged out of is one that needs a login (`agent_hub.models.access.own_refusal`, the amendment of 2026-12-16 of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md)): no session runs on it, it bars no free subscription, and paid DFX access stays barred without the owner's setting `fallback_own_to_dfx` or the task's consent.
   A logged-out record of an organization, or one a person released for it, needs a login as well for a session of a pinned task and for a hosted orchestrator an organization serves: neither has paid access behind it, so it fails for want of an access and a login continues it.
   A session that runs on the record already stays until its provider refuses it.
   Only a hosted orchestrator moves at its next decision when another organization of its owner has a login its device can open: that one serves it then, a subscription again and never paid access.
   To a session without a pin it is offered as before, because its walk would go on to paid DFX access without it.
   When the hub chooses the access kind of a task, such a record of an organization counts as one with a login, and an own one keeps DFX access barred without that setting; only a hosted orchestrator goes on to an own API key beside an own one ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), amendment of 2026-12-29).
4. **A view without a device counts an access only where one device does everything.**
   The check before a canary asked for each condition whether some device meets it: one device could serve the organization and another one open the record.
   One and the same device now serves the organization that offers the record, announced the feature it needs, is a platform device where the operator's pool alone releases it, is of the kind the record verifies for, and opens the credentials of its owner (`agent_hub.scheduler.reach`).
   What the organization itself offers without a needed feature counts without a device only while it verifies on both kinds of devices.
   A record an excluded platform device wrote is therefore no access of an organization that has platform devices alone.
