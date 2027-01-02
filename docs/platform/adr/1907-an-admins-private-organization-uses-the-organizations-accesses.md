# ADR-1907: An admin's private organization uses every access of the organizations its owner is an admin of

Status: Proposed (2026-12-21); amends [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) section 1 (the one rule) and section 3 (the runner's check), and [ADR-090](090-every-subscription-logged-in-centrally.md) section 3 (where a released subscription is used).

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-73](../KONZEPT.md#e-73), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A session of a person's own private organization uses every model access the person's tasks in an organization may use where the person is an active admin - the organization's own subscriptions (also its subscription of the second program), the members' subscriptions released to it and the operator's pool granted to it - with the same selection and the same limits.
  The hub, the runner and the central relay apply it through one rule each side, from the current membership; the use stays on the record that served it, with the private organization as the using organization.
  Behind the switch `admin_private_accesses` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Scope

- An active admin of an organization has the same subscriptions in the admin's own private organization as in that organization: a session of the private organization may use every subscription the admin's tasks in that organization may use.
- This holds for active admins only; a member who is no admin gains nothing.
- Every access counts: the organization's own subscriptions (also its subscription of the second program), the operator's pool granted to it and the subscriptions members own personally and released to it.
- The runner and the central relay admit such an order through their own verified logs (section 4).

## The device keeps its admission check

The runner's and the relay's check of such an order against their own verified logs (section 4) is an admission check on the device in the sense of rule E-76 (`REVIEW.md`, "A device decides nothing"); it stays on the device as a check against a dishonest hub.

- The ground is [ADR-820](820-a-device-decides-nothing.md) section 3 point 3: a cryptographic check that protects the device from a dishonest hub (signatures, the verified log; zero trust) stays on the device.
  The check decides nothing the hub does not decide first: the hub chooses the record and orders it (section 2).
  The runner and the relay only refuse an order their verified logs do not entitle: the session's organization private with its owner as the only active user member, the owner an active admin of the other organization, which the device acts in.
  So a hub that orders a record of an organization the owner is no admin of gets a refusal, not a use.
- The part of the central relay (`agent_runner.relay.resolver.ExecutorResolver.served`) runs on the central executor, which is central and no device in the sense of ADR-820 section 1; it is recorded with the runner's part because both share `agent_runner.model.hosted.admin_orgs`.
- The inventory records the check as item AP-01 with the verdict `stays` (`docs/platform/runner-logic-inventory.md`, [additions-admin-private.md](../runner-logic-inventory/additions-admin-private.md)): `agent_runner.orgs.book.admin_member`, `agent_runner.model.hosted.admin_private_on`, `admin_orgs` and `private_served`, and the relay's `ExecutorResolver.served`.
  None of these names has the shape the guard's scan flags, so `tests/platform/runner_decisions/stays.json` holds no entry for them; the module table names AP-01 for their three modules.
- The like checks of the hosted orchestrator's private organization (RV-03, `book.private_refusal`) and of the sealed use (MQ-24) keep their verdicts; this section covers the check of this order only.

## The organization's own subscription of the second program

The organization's own subscription of the second program (ADR-1882 as amended) is one primary `openai_subscription` record held under the organization's credential key, and any further ones beside it.
Amended 2026-12-27 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of 2026-12-27: both programs alike for a person"): each of them serves by the mirror of its use, which names the organization unless an admin chose otherwise.
On a device that announced `model.program_records` a session of P takes the further records of P and of every X as a session of X does, all of them in one ranking (`access._program_reads`, `shared.ADMIN_FURTHER`); they count toward the volume bound of section 7a.
It is released and opened like the organization's first-program subscriptions: to a session whose device holds the organization's credential key (`access.released_owners`), opened there by its runner (`agent_runner.model.ordered._program_org`).
Its readers are the decision's step `agent_hub.models.access.candidates` over `_program_reads` (`org_record`), the model picker's `agent_hub.models.choice._family_access` and the opening of the record (the device's `agent_runner.model.ordered._program_org`, the relay's `agent_runner.relay.resolver.ExecutorResolver._organization`).
They read the session's own organization; for a session of P they also read the organizations X, as the scope above requires.

- A session of P may use the organization subscription of the second program of every X, with the same selection, limits and accounting as a session of X, behind the same switch and through the same readings of `shared.PAIRS` (sections 2, 4, 5 and 7).
- The device that opens the record - the session's runner (`ordered._program_org`), and the relay where it still opens one (`ExecutorResolver._ordered_shared`) - admits it from its own verified logs and opens the record with X's credential key.
  This is the admission check of the section "The device keeps its admission check", on the same ground (ADR-820 section 3 point 3), recorded under the inventory item AP-01.
- While the switch is off every reader runs exactly develop's statements and parameters.

## Context

- ADR-788 section 1: a session of organization O may use exactly the further subscriptions `released_in(connection, [O], platform)` names - those whose use names O while their owner is an active member of O (or O itself owns them, ADR-1892), and the operator's pool while the verified platform log grants it to O.
- A person's private organization P (`hub.org.private`, the person its only active user member) is an organization of its own: its sessions got none of the accesses of another organization, also when the person is an admin there.
- The only exception was the hosted orchestrator (ADR-320): its main session in P runs on the subscriptions of one organization of its owner (`agent_hub.models.access.pool_org`), admitted by the runner from its verified logs (`agent_runner.model.hosted.served_for`).
- The runner checks the sealed use of a record on top of the hub (ADR-090 section 3): it uses a record for a session of O only when the sealed use allows O; the hub can only narrow (ADR-788 section 3).

## Decision

### 1. The rule

- A session of an organization P is served for P and, while the switch `admin_private_accesses` is on, for every other organization X where P's only active user member - the session's owner - is an active admin now.
- P must be private, and its owner must be its only active user member (the condition of the hosted orchestrator's private organization).
- A member of X who is no admin, another person's private organization, an organization that is not private and a session of another owner gain nothing.
- The hub implements it once: `agent_hub.subscriptions.shared.PAIRS`, read by `admin_orgs` (P and its owner to the organizations X), `admin_orgs_of` (several P at once) and `admin_private_of` (X to the organizations P).
  `serving(org, owner)` is P and its organizations X.
- The rule is read from the membership rows (`hub.org_member`, the projection of the verified membership logs) at every decision, never cached: an admin who is demoted or removed is no longer served at the next decision, and a running session on such a record is moved by the next decision of the periodic job (ADR-788 section 4 as amended by ADR-818 section 6).

### 2. Selection and limits

- The decision of a session's access (`agent_hub.models.access`) asks `released_in` for P and its organizations X (`Scope.admin`, `admin_served`), and the operator's pool serves when P or one of them is granted; the walk, the ranking, the eligibility and the limits are unchanged.
- Only organizations X the session's device acts in count, and only while the device's runner announced `model.admin_private` (`shared.ON_DEVICE`, `agent_hub.device.features.ADMIN_PRIVATE`): the runner admits no other organization (section 4), a device of P that does not act in X carries no access of X, and an older runner would refuse the order (section 4).
- The device must also be assigned to a workgroup of X (`shared.ASSIGNED`, `hub.wg_device`): the device state lists a device's shared rows only for the organizations it is assigned in, and the runner admits a shared order only when its row names X, so a device that is a member of X without a workgroup there would refuse the order (`not_released`).
- A record keeps one access key (its ID) whoever uses it, so `hub.access_limit`, the readings, the placements and the probation of X's records count a session of P exactly as one of X.
- P stays the organization of the decision: `access_decision.org_id`, its DFX access (`platform_step`), its credit and the notices of an outage are P's.
- The organization's own subscription of the second program (ADR-1882 as amended, the section "The organization's own subscription of the second program" above): a session of P pinned to that program's subscription goes through the walk of the first program ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 2, "one walk for both agent programs").
  P's records and those of each X of `admin_served` - the decision's reading with its device conditions - stand in one ranking (`access._program_reads`, `access.candidates`).
  The records of all X are found in one statement (`shared.ADMIN_RECORDS`, with the volume bound of section 7a) and their release in one batched `released_owners` call (two statements, `_ELIGIBLE_OWNERS` and `_ORG_OWNERS` of `eligibility.eligible_owners`).
  Both are read once per pass of `decide_again` (`Pass.shared`); limits, readings, needs and marks are one statement each for all records.
  Each record of X is judged exactly as for a session of X: released by the same one rule as P's own record (`access.released_owners`: the session's device holds X's credential key), its limits under the record's ID and for X's primary record also X's family key, its newest reading; a wait names the earliest release among them.
  The former access of a move (`Reader.former`) judges the very record the order names, P's or an X's.
  Only the owner's own record is held while its provider refuses it (`access._holds`).
  A session on a refused record of P or of an X leaves it for a free one, or looks again after `limits.PROBE` when nothing else serves it.
  The hold by urgency judges such a session by the figure of the second program's subscriptions of the organization that holds the record its order names, P or X (`figure_org`).
- The hosted orchestrator keeps its own rule (`pool_org`); a session that is the hosted orchestrator gets no organizations X on top.
- The same rule decides the model picker of P (`GET /v1/orgs/{org}/models`, `choice.shared_with`), the default access kind of a workgroup of P (`agent_hub.agents.defaults`), the occasions on which the hub decides again (`agent_hub.models.occasions`: a release or reading of X's record also looks at the waiting sessions of P) and the names an explanation shows (`agent_hub.models.explain`).
  For the second program's subscription the picker of P counts the records of the organizations X (`choice._family_pool`, `shared.admin_records`) in its pool, judged as those of the first program.
  The access of a Review 2 reviewer of a task of P (`agent_hub.agents.review_child._access`) counts them as well, in the walk's order: the owner's own record, then P's records and those of the organizations X where the crossing rules allow it, then an API key or the base model.
  Since 2026-12-29 it goes only to the devices that admit an order of the organization whose record serves it (`shared.admin_orgs_by_device`, the rule of the decision and of the placement): a device of P that opens nothing else gets no reviewer.
- These views have no device; they count an organization X only while at least one device assigned to a workgroup of P (`shared.IN_PRIVATE`) acts in X with an assigned workgroup there and announced `model.admin_private` (`shared.ON_ORG_DEVICE`) - the device condition of the decision for some device of P.
  Such a device must be one the placement could put a session of P on: active, and named by no central certificate (`shared.RUNS_SESSIONS`, as `agent_hub.scheduler.load` places sessions; a central executor runs no session VM).
  So no view promises what no decision can keep: while no device of P can serve X, the picker of P does not offer X's pool, the default of a workgroup of P does not switch to `subscription` because of X, P's quotas and figure count nothing of X, and no occasion of X wakes a session of P.
  The decision itself still asks the session's own device: a device of P that does not serve X while another device of P does gets no order on X's records.
- The placement of a new session of P asks the decision's reading for every candidate device at once (#2397, `agent_hub.scheduler.reach.subscriptions` with `private`): `shared.admin_orgs_by_device` is `ADMIN_ORGS` with the same `ON_DEVICE` (`shared.on_device`) over all candidates in one statement.
  The volume bound of section 7a is counted once over the union of the devices' sets (`shared.withheld_sets`, fail closed: the count grows with the organizations it is over, so a union within the bound holds each device's set within it, and above it every device keeps only P's own accesses, as the reads of the served records over that union fail closed anyway).
  Before, one count per distinct set grew with the candidates (Review 2 of #2397 at 008f614).
  On a device whose runner opens further records of the second program (`model.program_records`, ADR-1882), a task pinned to its subscription also counts the further records of P and of each X served there (`shared.org_held`, `shared.admin_further`), the records the decision may take there.
  Each candidate then opens what the decision there may take: the releases of P and of the X served on that device, or for the second program's subscription P's own record, the records of those X and the owner's own one.
  A candidate that opens none is not taken while another usable candidate opens one (`agent_hub.scheduler.reach.lacking`); without such a candidate the candidates stay as they are.
  So a session of P whose owner holds no own subscription is no longer placed on a device of P only, where its decision finds none of X's accesses (`combination_unavailable`, detail `credential`).
  The served records are read once for all candidates together: `released_in` with `private` (and for the second program's subscription `shared.admin_records`) reads them over P and the union of the X served on any candidate and holds the volume bound of section 7a over that union.
  So when each candidate's set is under `ADMIN_PRIVATE_LIMIT` but the union is over it, the placement falls back to P's own releases (fail closed, the former placement), while the decision on a device whose own set is under the bound would serve them; such a session may then be placed as before, on a device where its decision finds no access.
  The placement reads the switch from the configuration the hub bound (`agent_hub.scheduler.settings.access`), as the decision does, never from the configuration of the route or job that places.
  Only while the switch is off does the placement read the workgroup's organization without whether it is private (`load.ORG_OF`), and it then asks for no X.
  While the switch is on, every session of any organization reads its workgroup's organization with whether it is private (`load.PRIVATE_ORG_OF`, a join with `hub.org`) instead of `ORG_OF`.
  The placement judges a session of the second program's subscription like one of the first program's, in every organization and whatever the switch: one path (`reach.subscriptions`) takes the records of the program as data.
  A session of a private organization on whose candidates the rule serves no X also reads `shared.ADMIN_ORGS_BY_DEVICE` (and the one count of `shared.withheld_sets` when that finds a set) before it is judged as one of any organization.
  This placement runs wherever the hub places a new main session, in one of two forms: `load.decide` and `load.choose_reaching` judge the device chosen first and all usable candidates only when it opens none; `load.elsewhere` (through `capacity.room.plan`) judges every usable candidate but the device a task leaves (`load.with_reach`).
  The main session of a new task (`POST /v1/tasks`, V7) and of a follow-up (`POST /v1/tasks/{task}/prompts`, V6) is no longer placed in the request, since #2763 ([ADR-2431](2431-multi-session-routes-place-after-the-answer.md) decision 9 as amended).
  The request leaves it waiting (`tasks.service._placed`, `_follow_up_placement`: `scheduler.core.AFTER_ANSWER`), and the scheduler's worker places it right after the answer (`scheduler.reschedule`), where this placement runs as for every waiting session.
  The routes that still run it inside the request (#2397, each named with its entry of the hub-call inventory):
  - `POST /v1/tasks/{task}/prompts`: before the locks the room of a task waiting on a short device (`capacity.rebalance.prepare`, `room.plan`) and after the end of a session a move released (`prompts.task_move_plan`, `room.plan`), then, for a follow-up within `prompts.MOVE_COOLDOWN` of that end, the placement like that end (`_follow_up_placement`, `prompts.moved_to`) (V6);
  - `PUT /v1/tasks/{task}/model`: the successor of a start taken back from a device without `task.model` (`models.choice.replace_outdated`, V25);
  - `POST /v1/device/outbox` with a session transition: the attempt after a capacity refusal (`sessions.retry.start`), the successor of an interrupted session (`transitions._continue`) and the next session after an end (`prompts.carry_over`) (V2);
  - the same route before the locks: the room of a released session's end (`prompts.move_plan`) and of a turn's end with `move_after_turn` (`rebalance.prepare_after_turn`) (V2);
  - `POST /v1/device/work-start`: the plan of a move the admission weighs (`capacity.starts._move`, `room.plan`, V23);
  - `POST /v1/me/telegram/test`: the owner's ended orchestrator session placed again (`monitorops.orchestrator.place`, V42).
  The routes whose sessions the scheduler's worker places right after the answer since #2431 (ADR-2431; the rule is judged on the worker, by the same `load.choose_reaching`, not in the request):
  - `PUT /v1/me/credentials/{kind}` and `PUT /v1/device/credentials/{owner}/{kind}` with a model credential of a user: the attempt of each of the owner's tasks that failed for want of model access, at most `model_retry.IN_REQUEST` (5; two since #3004) created in the request and the others by `model_retry.continue_later` (`sessions.model_retry`, V48, M54);
  - `POST /v1/device/pr-watch`: a session started for a conflict, at most `watch.STARTS_PER_REPORT` (1 since #3005, two since #2638, five before) per report (`contexts.watch._start`, V17);
  - `PUT /v1/tasks/{task}/placement`: the waiting sessions of the workgroup (the signal `sessions.waiting`, `scheduler.reschedule`, V-PR2431).
  The jobs that run it (no request path):
  - `scheduler.jobs.sweep` and `scheduler.signals.run` (`reschedule`), the scheduler's worker among them;
  - `capacity.balance`, `capacity.rebalance` and `capacity.stuck` (`room.plan`);
  - `failover.sweep`, `failover.outdated`, `failover.keyless` (`load.monitor_holder`) and `failover.watchdog`;
  - `sessions.overflow`, `monitor.jobs.sweep` and `heal_orchestrators`;
  - the coordinator's and the open pulls' steps (`openpulls.store.start_main`) and the auto-fix sweep (`contexts.watch._start`).
  Measured with the switch on at the volume bound of 180 candidates, with a private-only device online beside a serving one and every placement judging both by the one rule: every request that places one session below 100 ms by the hub's measure.
  The figures are in the entries named above, in `tests/platform/hub/models/test_admin_private_access_timing.py` and in `tests/platform/hub/models/test_admin_private_placement_timing.py`.
  A whole placement of such a session took at most 10.6 ms (`load.decide`) and 6.1 ms (`load.elsewhere`) in the first file.
  Before #2431 a route that placed several sessions in one request (`model_retry.after_credential`, `contexts.watch`, `scheduler.reschedule`) paid a placement per session in the request, as it paid the placement without the switch, and bounded their number only by the report's items (`contexts.watch.ITEMS_MAX`).
  Driven in the second file on heads of #2397 before #2431 was merged, `PUT /v1/tasks/{task}/placement`, `PUT /v1/me/credentials/{kind}` and `POST /v1/device/pr-watch` crossed 100 ms from about four sessions in one request on; #2431 records those cells (V-PR2431, V48 and V17 of the hub-call inventory).
  Those figures stay as the state before #2431 (ADR-1191 section 6), the switch off making exactly the statements before #2397; one session per request, slowest of 20 (develop 6b89102 / switch off / switch on): the placement choice 29.3 / 14.9 / 35.3 ms, the credential write 23.5 / 19.2 / 31.0 ms, the conflict report 28.1 / 15.7 / 32.2 ms.
  The heavy series crossed 100 ms on develop and with the switch off as well (at most 293.3, 259.4 and 1,469.4 ms on develop), so the overrun was older than #2397; in the same run the rule added about 10 to 14 ms per session placed (22.4, 21.1 and 21.1 against 12.6, 6.8 and 7.9 ms).
  The merged repair is #2431 (ADR-2431): these routes leave every placement to the scheduler's worker right after the answer.
  The credential write creates at most `model_retry.IN_REQUEST` (5; two since #3004, V48) attempts in the request and the worker the others, and a report starts at most `watch.STARTS_PER_REPORT` (5; two since #2638, which measured five starts too close to the bound, one since #3005, V17).
  Since that merge the second file measures each request by the hub's measure, drains the worker outside the measure and asserts that every waiting session is placed there by the rule, every request and every statement of the worker within 100 ms.
  On 9049aa0's code (test run tr-c44c600ebce5), slowest request with the switch on / off: the placement choice 25.5 / 12.3 ms, the credential write 38.9 / 78.9 ms (20 failed tasks), the conflict report 81.6 / 91.6 ms (100 items, 5 started); the worker's statements at most 3.6, 16.3 and 5.6 ms with the switch on (V-PR2431, V48, V17).
- Every reader takes the switch from its own configuration and passes it on: a route the request's (`config.features`), a job the job's, the decision and the placement the configuration the hub bound (`agent_hub.scheduler.settings`, `Facts.admin_on`).
  Without that binding no decision is made and the placement judges as with the switch off; so right after a start the views answer by their configuration and no decision is made before the binding.

### 3. The list

- `GET /v1/me/subscriptions` (`shared.usable_by`) and its summary need no change: the owner of P is an active member of every X, so the owner's list shows X's releases already.
- So what a session of P may be placed on is exactly what its only user's list shows (ADR-788 section 2 l).

### 4. The runner and the central relay

- The hub names the switch in the device state: `subscriptions.admin_private` (`contracts/changes/ADR-1907.md`).
- While it is true, the runner's check of an order (`model.ordered.entry`, the renewal of `model.gateways`) and the central relay (`relay.resolver.ExecutorResolver`) take, besides the session's own organization, every organization `agent_runner.model.hosted.admin_orgs` names.
- That function reads this device's verified logs only: the session's organization is private with the owner as its only active user member, and the owner is an active admin of the other organization, which this device acts in.
  It is a check against a dishonest hub under ADR-820 section 3 point 3 and stays on the device (the section "The device keeps its admission check" above; inventory item AP-01, verdict `stays`).
- The runner still requires the hub's row to release the record for that organization (`Pool.lists`), and both still require the sealed use to allow it (`sealed_allows`: named, or the pool by the rule of ADR-090 section 3); nothing else is widened.
- The relay checked the sealed use against the session's organization only and reads no rows; it now checks it against those organizations as well, with the same sealed-use rule.
- The organization's own subscription of the second program may hold a sealed use since 2026-12-27; without one it serves its organization.
  The session's runner opens P's record first, exactly as before.
  Only when that does not serve the ordered record, it opens the record of each X of `admin_orgs` by its own verified logs, with X's credential key and only when its cached record is exactly the ordered one (`agent_runner.model.ordered._program_org`, `_served_opened`); else `unreadable` or `missing`, as before.
  The central relay does the same where it opens such a record (`ExecutorResolver._ordered_shared`).
- The field is named only while the switch is on; without it (also from an older hub) the runner and the relay check exactly as before.
- The runner of this change announces `model.admin_private` in `Agent-Features` (`agent_runner.sync.ws.FEATURES`, the existing capability report of ADR-060 decision 6).
  The hub orders an access of X to a session of P only on a device that announced it (section 2): an older runner would refuse such an order (`not_released` or `sealed_use`).
  The hub keeps a runner's refusal as a limit of the record on that device for every session (`runner_refused`, `agent_hub.models.limits`), so X's own sessions there would lose the record for five minutes with every new decision of the waiting session of P.
  The central relay is a runner as well: the sessions of a platform device whose runner announced `model.relay` reach their model through any central executor that announces `central.relay` (ADR-538 section 1), and an older executor checks the sealed use against the session's own organization only, answers `sealed_use` and reports `access_refused`, which the hub keeps the same way.
  So for such a device the hub orders an access of X only while every executor that announces `central.relay` and meets the minimum runner version announced `model.admin_private` too (`shared.RELAY_ADMITS`, part of `ON_DEVICE` and `ON_ORG_DEVICE`); an offline executor counts, since it takes sessions again once it is back.
  Such an executor must also be an active device member of P and of X (`shared.EXECUTOR_OUTSIDE`): the relay admits the order only through its own verified logs, which name only the organizations it acts in.
  `agent_runner.orgs.book.private_refusal` answers `org_not_acting` for P and `agent_runner.model.hosted.admin_orgs` walks the organizations it acts in, so an executor certified before its join, or unassigned from either, would answer `sealed_use`.
  Only an executor that can still serve the relay counts: an active platform device certified at or before its newest central certificate (the condition of `agent_hub.central.store.executors`, read from `hub.device` and `hub.central_certificate`); a decertified or removed executor no longer holds the feature back.
  What differs from `executors` is that it verifies the certificate and the certification against the platform log under the root key, which no statement can; a stored certificate that no longer verifies would still hold the feature back, never give an order.
  A device without the feature, and a device of the relay while an older executor takes the relay, get exactly the orders they got before.
  The runner of this change carries out something an older one does not, so it raises the runner version by one raise file, `runner_raises/ADR-1907.json` of the kind `rule` in both packages (`agent_runner.sync.ws.RUNNER_VERSION`, `agent_hub.device.runner_version.RELEASE_VERSION`, CONTRIBUTING.md "No work below the minimum runner version").
  Its number is the frozen version plus the raise files in merge order and is known only after the merge (ADR-1299, amendment of 2026-12-22).
  The minimum runner version (E-89) stays: since ADR-1932 it rises for VM operation only, and here the hub needs nothing of an older runner or executor - raising it would instead stop all work on every older device, whatever the switch.
- A session of P runs only on a device that can open the record (`eligible_owners`): a member's record on a device eligible for that member's `CK`, an organization's record on a device that holds the organization's key.
  No key wrap changes.

### 5. Accounting

- The use stays on the record that served it: a `usage` item of a session of P on a record of X is kept in `hub.subscription_usage` (`agent_hub.subscriptions.outbox`: `UPSERT_SERVED` with P and its organizations X, `shared.admin_orgs`), with `credential_id` the record of X and `org_id` the session's organization P.
- The accounting reads the rule alone (`PAIRS`, the switch and the record's release in `UPSERT_SERVED`), not the device conditions of section 2 (`shared.admin_orgs` with `devices` false): a use the hub ordered and the runner admitted is kept even when a device or an executor changed since the order.
- Every other session, and every session while the switch is off, keeps the former statement and parameters (`UPSERT`, `tokens.RECORD`).
- So the record's figures, quota estimates and limits count the use exactly as one by a session of X, and P's own figures and its session billing (KOR-31) stay P's: no parallel structure.
- `hub.token_usage` names it `shared` for P (`agent_hub.subscriptions.tokens`, the same organizations).
- A use of X's subscription of the second program is accounted as a use by a session of X: it is no `claude_subscription`, so neither keeps a row of it in `hub.subscription_usage` (it has one since 2026-12-27, ADR-1882), and both keep their limits and readings under the record's ID and X's family key (`limits.own_key`, `agent_hub.models.outbox.quota_read`).
- While the switch is off, or once the admin role is gone, such an item is dropped from `hub.subscription_usage` as before.

### 6. What X's people read of such a use

- The owner of a member's record (`GET /v1/me/subscriptions/usage`, every row of an own record): the person (the admin's user ID), the session ID, the task ID, the five-minute slots and the figures; `readable` false, so `wg_id` and `org_id` are null and the owner's client opens no task title.
  That is what any use of an own record by a session the owner does not read already shows; P's name, its workgroups and every content stay sealed.
- Any other member of X (the workspace view, ADR-896): nothing of the use but the record's totals - the base of every `token_share` and the measured percentage - because the rows of P's sessions carry `org_id` P, which is no workspace organization of theirs.
- An admin of X reading an organization's own record sees it as a member does: only the totals.
- X's organization views (`GET /v1/orgs/{org}/usage/hours`, the costs and value of ADR-1164) count P's use under P, not under X.
- A hold by urgency of a session of P is P's row (`hub.urgency_hold.org_id` P, section 8): X's people see nothing of it - not in `urgency_holds` of their summary, not in X's backup export (`backup/tables.py`, `ORG_ROWS`), which carries P's session and task IDs only in P's own export.
- Events stay end-to-end encrypted for P as before.

### 7. Performance

- One statement per decision reads the rule (`ADMIN_ORGS` with `ON_DEVICE`, by the primary keys of `hub.org_member` and `hub.device` and the index `org_member_principal`); none while the switch is off.
- The views read it with `ON_ORG_DEVICE` (the devices of P by the primary key of `hub.org_member`, each probed in X and in `hub.device` by primary key).
- The usage handler adds one statement of the rule alone (`ADMIN_ORGS` without a device condition), while the switch is on, for every item that names a record, whatever the session's organization.
  It finds organizations only for a session of P; every other session keeps `UPSERT` and `tokens.RECORD`.
- A session of P pinned to the second program's subscription adds, while the switch is on and `admin_served` names organizations X, one statement for their records (`shared.ADMIN_RECORDS`, probes of the unique index `credential_owner_primary`, with the count of section 7a), run with the count's settings (`shared.pinned`: three statements).
  Only when an X holds one, it adds the release's read once for all of them (one batched `released_owners` call, two statements) and one statement each for the limits, readings, needs and marks of all records, as for a session of X; in a pass of `decide_again` the records' statement and the release are read once for all sessions.
  The picker of P adds `ADMIN_RECORDS` once, and `ADMIN_FURTHER` once while a device of P opens further records.
  A Review 2 reviewer's access of a task of P (`review_child._access`) follows the walk's order: the owner's own record first, then, only when that does not serve and the crossing rules allow it, P's records.
  Only when P holds none or none of them is usable, it reads the organizations X (`ADMIN_ORGS` without a device) and their records (one `ADMIN_RECORDS`).
  Only records the hub's verdict verifies count, those of P asked once and those of all organizations X once (`review_child._verified`).
  The records of one organization are judged together (`review2_fallback.judged`), one organization after the other up to the first with a usable one, before an API key or the base model.
  Figures: `test_the_second_programs_decision_of_the_private_organization_answers_within_the_maximum` of the timing test below, 3 organizations X each holding a record, one-core work VM, one run under the `timing` job's command on 2026-12-23.
  The release is real, no stub: the session's device holds each X's key, so the decision reads `released_owners` itself (no relay takes part).
  Each of 20 calls of `access.decide` is timed around the hub's function and held to 100 ms; on the merge e2c0a48 (develop d1ad0a5 into 57d87ad): P's session 1.2 to 4.8 ms, a session of an X 3.7 to 6.1 ms; P's model picker 7.5 to 12.7 ms by the hub's measure of each request ([V7](../hub-call-inventory/V7.md)).
  The earlier figures were taken while a relay opened the record (2.1 to 7.6 ms after ac0e68a; 6.3 ms on 6bad653 with the relay's reads replaced by constants) and are superseded; the CI timing job's verdict is outstanding like the others.
  The request that carries it is `POST /v1/tasks` of a task of P pinned to the second program (`test_a_second_program_task_of_the_private_organization_is_measured`).
  By the hub's measure of each of 20 requests in the run on the merge e2c0a48 it took 25.7 to 47.2 ms at 3 admin organizations with a record, 25.7 to 46.5 ms at 20 with the first free, 28.3 to 47.5 ms at 20 with only the last free (every record's step read); none at 100 ms or more ([V7](../hub-call-inventory/V7.md)).
  On 9483db7 the decision took 1.4 to 5.6 ms (an X 4.4 to 7.9 ms) and that request 25.4 to 47.5 ms.
  On the merge c62d239 (develop 6083e04 into 6f6c752) the decision took 1.6 to 5.7 ms (an X 4.7 to 7.8 ms), that request 26.4 to 48.6 ms and the preferred reviewer's `subagent.request` 26.1 to 49.1 ms over its four scenes; none at 100 ms or more.
  On the merge 159a9e7 (develop b0f8be7 into 816a70e) the decision took 1.9 to 6.2 ms (an X 5.1 to 8.8 ms), that request 27.7 to 75.2 ms and the preferred reviewer's `subagent.request` 29.5 to 91.5 ms over its four scenes; none at 100 ms or more.
  On the merge 3e0f96b (develop 5d44a91 into ac29d2c) the decision took 1.1 to 4.4 ms (an X 3.6 to 6.2 ms), that request 22.5 to 42.5 ms and the preferred reviewer's `subagent.request` 23.7 to 75.7 ms over its four scenes; none at 100 ms or more.
  On 9cb74c1 (the volume bound, section 7a) the decision took 2.8 to 6.2 ms (an X 4.0 to 6.9 ms), that request 23.0 to 40.7 ms and the preferred reviewer's `subagent.request` 24.4 to 41.8 ms over its four scenes; none at 100 ms or more.
  On the merge b72965c (develop 87e1fcf into 0b9322f) the decision took 2.6 to 6.2 ms (an X 4.1 to 6.7 ms), that request 22.9 to 55.5 ms and the preferred reviewer's `subagent.request` 23.4 to 54.6 ms over its four scenes; every one of the run's 383 timed requests stayed below 100 ms.
  On f07034e (each branch of the count returns at most 181 records, section 7a) the decision took 2.4 to 6.2 ms (an X 4.3 to 6.6 ms), that request 22.8 to 39.5 ms and the preferred reviewer's `subagent.request` 24.5 to 37.6 ms over its four scenes; every one of the run's 383 timed requests stayed below 100 ms.
  On the fixes of Review 2 of 7fd5b18 (the count over the retained organizations, the fail-closed read, its pinned plan) the decision took 2.2 to 6.4 ms (an X 4.1 to 6.7 ms), that request 23.4 to 60.2 ms and the preferred reviewer's `subagent.request` 19.4 to 49.8 ms over its four scenes; every one of the run's 383 timed requests stayed below 100 ms.
  On the merge 2f61a93 (develop 993f280) the decision took 1.9 to 5.4 ms (an X 3.8 to 6.8 ms), that request 24.9 to 45.8 ms and the preferred reviewer's `subagent.request` 26.2 to 65.2 ms over its four scenes; every one of the run's 383 timed requests stayed below 100 ms.
  On the merge 192f467 (develop d53cf14) the decision took 1.6 to 4.8 ms (an X 3.4 to 5.4 ms), that request 22.3 to 44.3 ms and the preferred reviewer's `subagent.request` 23.3 to 48.1 ms over its four scenes; of the run's 383 timed requests one went over, 108.4 ms right after a restart before the job (below).
  On b88a89a (#2370, the read and its count in one statement, section 7a) the decision took 1.9 to 4.3 ms (an X 2.9 to 4.5 ms), that request 17.0 to 32.0 ms and the preferred reviewer's `subagent.request` 18.4 to 33.2 ms over its four scenes; every one of the run's 383 timed requests stayed below 100 ms.
  The preferred reviewer's `subagent.request` of a task of P (`test_a_preferred_reviewer_of_the_private_organization_is_measured`, through the registration route), by the hub's measure of each of 20 requests:
  27.3 to 37.2 ms at 3 admin organizations with the first free, 26.6 to 41.2 ms at 3 and 30.2 to 43.3 ms at 20 with only the last free (every quota checked); none at 100 ms or more ([V33](../hub-call-inventory/V33.md)).
  Each used-up record costs one statement of `quota_used_up` when a stored limit holds, two when only its newest reading shows it used up; at 20 organizations used up by their readings alone the request took 34.3 to 71.7 ms on d6ec799's code, none at 100 ms or more.
- No index and no migration: the plans use the existing keys.
- Figures: the timing test `tests/platform/hub/models/test_admin_private_access_timing.py`, recorded in the pull request.
- At 1,000 released records the release statement of ADR-788 (`shared.RELEASED`) passed the JIT thresholds; its repair is a pull request of its own (#1930, merged before this one).
- The decision costs about 0.09 ms per candidate with warm signature checks and about 0.19 ms right after a restart (the verdict of each record, `agent_hub.subscriptions.verdict`), for a session of any organization alike; that cost is not changed here.
  The pull request #1942 (the dates of a reading parsed by their places, the signature checks made at the write and by a job outside the request), merged before this one, makes it cheaper.
  With it a new task of a private organization at 3 admin organizations of 60 released subscriptions each (180 candidates) was measured below 100 ms in the runs named below, also at the volume of V7, and over it in single requests later ([V7](../hub-call-inventory/V7.md) of the hub call inventory).
  #1942 is no full repair: at 1,000 candidates - a private organization whose admin organizations together release 1,000 subscriptions, as 5 of 200 - `POST /v1/tasks` of its new task does not hold 100 ms, neither right after a start before the job `subscriptions.warm_signatures` has run nor with every signature check made by that job before.
  Warm, on this pull request merged locally with #1942 at 3f6dc25 (one-core work VM, `verdict.warm` over all 1,000 records first, 20 single requests per run timed at the client, six runs): 3 of 120 requests at 100 ms or more (100.5, 105.3 and 120.5 ms).
  The slowest per run took 99.1, 120.5, 96.2, 100.5, 94.4 and 99.5 ms, the median per run 76 to 80 ms; inside them the decision took 49 to 50 ms at the median and up to 66.0 ms, the default access kind (`agents.defaults._pooled`) about 5 ms and up to 8.3 ms.
  A review measured the same way 6 of 40 at 100 ms or more (112.8 to 158.6 ms).
  Without the warm-up the decision took 101.3 and 97.3 ms and the call 163.3 and 155.7 ms (the slowest of 20, two runs).
  What these runs measured: `POST /v1/tasks` (V7) of a private organization at 180 candidates (3 admin organizations of 60) with #1942, 0 of 160 single requests at 100 ms or more.
  Of them 60 were in the committed timing test (3 runs, the signature checks made by the first requests), 80 at the volume of V7 after the warm-up (4 runs) and 20 at that volume without it (1 run); no state right after a full restart of the hub and its database was measured.
  `POST /v1/tasks/{task}/prompts` (V6, a follow-up that starts a new main session) and `POST /v1/device/operations` with a `subagent.request` (V33) were measured as requests at that volume as well, the hub's request alone timed.
  Under the CI `timing` command with #1942, with the signature checks made by earlier sessions: 0 of 60 each at 100 ms or more, slowest 47.4 and 41.4 ms (the committed timing test asserts the bound on each of their requests).
  Without #1942 that timing file is red: `POST /v1/tasks` took up to 104.1 ms and `POST /v1/tasks/{task}/prompts` up to 110.1 ms under that command, so #1942 must be merged first.
  Later runs on the same kind of one-core work VM with the scenes warmed went over in single requests, recorded in the inventory as violations until a CI run measures them within the bound.
  They are warm `POST /v1/tasks` of 112.8 and 119.8 ms and, in Review 1 runs on aa92e07 and a3fc61d, 4 of 20 at 100.1 to 114.1 ms and 5 of 20 at 101.5 to 130.9 ms (V7), a `subagent.request` of 107.4 ms (V33) and follow-ups of 106.1 and 102.4 ms (V6).
  Right after a restart before the signature job, a Review 1 run on fd3df5b took `POST /v1/tasks` 77.7, 119.9 and 101.0 ms by the hub's measure (2 of 3 at 100 ms or more; the next run 83.2, 86.9 and 79.1 ms), recorded in V7 as a violation of that state until a CI run measures it within the bound, never held.
  A Review 1 run on ac0e68a took that series at 98.5, 101.0 and 99.2 ms (1 of 3 at 100 ms or more, V7), and a follow-up prompt at 101.3 ms (the client's 104.7 ms, 1 of 20, V6); both are violations until a CI run measures them within the bound, never held.
  The run on the merge 3e0f96b took that series at 76.5, 125.9 and 74.8 ms (1 of 3 at 100 ms or more, V7), a violation until a CI run measures it within the bound, never held.
  The run on the merge 192f467 (develop d53cf14) took that series at 108.4, 76.1 and 78.4 ms (1 of 3 at 100 ms or more, V7), a violation until a CI run measures it within the bound, never held.
  The run on 6c432ed (#2370) took warm `POST /v1/tasks` at 180 candidates 129.1 to 144.6 ms (20 of 20) and that series at 159.7, 156.8 and 157.0 ms (3 of 3, V7): its bounded release read (section 7a) made the count again for each release it read; violations until a CI run measures them within the bound, never held, and b88a89a counts once (383 of 383 within the bound).
  The run on 9cb74c1 took warm `POST /v1/tasks` at 180 candidates 45.2 to 111.5 ms (5 of 20 at 100 ms or more, V7), a violation until a CI run measures it within the bound, never held; the volume bound's count added 1.2 to 1.3 ms to each of its two reads in such a request.
  The same code on the merge b72965c, with the work VM's PostgreSQL back at its default `max_wal_size`, took that call at 38.4 to 60.4 ms (V7: no statement of the slow requests reached 50 ms, so the work VM, not the code, slowed them).
  V6, V7 and V33 remain violations; 180 candidates is the largest volume at which a served P was measured for them, with these recorded overruns, until the CI timing job (`platform timing N/M` of `platform-runner.yml` on GitHub's runners) measures it, and so the volume bound below.
  At 1,000 candidates V7 does not hold (above); between them nothing is measured.
- This overrun at 1,000 candidates is this feature's own: one private organization adds up the releases of several organizations, so it reaches a volume none of them has alone.
  It is neither held nor granted.
  It is recorded in the hub call inventory under the calls that run the decision ([V6](../hub-call-inventory/V6.md), [V7](../hub-call-inventory/V7.md), [V33](../hub-call-inventory/V33.md)) with its figures and its cause, the decision's cost per candidate (the verdict of each record).
  Its repair is option C, the precomputed candidate lists of a pull request of its own (#1963).

### 7a. The volume bound

- The hub enforces the measured volume itself: a private organization P whose candidates exceed `shared.ADMIN_PRIVATE_LIMIT` (180, the largest volume at which a served P was measured, listed with its reason in `tests/platform/fixed_limits.json`) is withheld, and then gets only its own accesses, as while the switch is off.
  With the bound in place 179, 181, 1,000 and 3,000 candidates were measured as well.
- Its candidates are those of the counting statement of the Consequences over exactly the organizations a reading retained for P (`shared.CANDIDATES`), each record once.
  They are the subscriptions of both programs the rule of `shared.released_in` releases for P and those organizations, the organizations' own records included, and every record whose use releases the operator's pool.
  It counts at least as many as the reading of the same organizations serves.
- One verdict decides it (`shared.withheld`), and every reading of the rule that serves applies it to the organizations it returns.
  `admin_orgs` with a device: the decision (`access.admin_served`), for both programs.
  `admin_orgs` without one: the model picker, the quotas, the default access kind and the explanation through `serving`, and the Review 2 reviewer's access.
  `admin_orgs_of`: the figure, the job `urgency.sweep` and the occasions; `admin_private_of`: the occasions, each private organization counted over the organizations of the reading without a device.
  So the verdict and the organizations a reading serves are one set: an organization the reading did not retain is neither counted nor served.
- The read of the records a reading serves judges the aggregate bound again, in the same statement.
  The releases: the decision (`access._org_reads`), the model picker (`choice.shared_with`), the default access kind (`defaults._pooled`) and the figure (`summary.org_rows`) read them with `released_in(..., private=P)` (`shared.RELEASED_BOUNDED`).
  The records of the second program: the decision's walk (`access._program_reads`), the model picker (`choice._family_pool`) and the Review 2 reviewer's access (`review_child._access`) read them with `shared.admin_records` (`shared.ADMIN_RECORDS`).
  Each of these statements reads the served records together with the count of `shared.CANDIDATES` over P and the organizations it asks, both programs (`shared.COUNTED`), so the verdict and the records it governs come from one snapshot.
  The hub's request transactions run under read committed and write, so the snapshot is that one statement, not a transaction of repeatable read.
  The count is a `MATERIALIZED` common table expression of that statement and runs once, however many records it reads.
  Above 180 the read fails closed (`admin_private_closed` in the log, with what it read): the releases keep only those that serve P itself, each with P as its only organization (`shared._own_only`), and no admin organization's record of the second program is served, as while the switch is off.
  So whatever is committed between the guard's count and that read - a release, a record of the second program, a pair - no path serves P from a snapshot whose candidates of both programs exceed 180.
  A session runs on one program, so a decision serves the records of one such statement; the model picker, which shows both programs, reads each from a snapshot within the bound.
- The count is one statement for the asked private organizations, read at every call like the membership and never kept across calls; in a pass of `decide_again` it is read once per private organization and exact organization set (`Pass.shared`), so a reading that retained other organizations counts again.
  It is made only while the switch is on and the rule names an organization for P.
  Each of its two branches (the named releases, the pool's records) returns at most 181 records with a `LIMIT` of its own, each use's record probed by the primary key of `hub.credential`, so the rows whose duplicates its `UNION` removes stay at most 362, whatever the volume.
  Until 2026-12-27 a third branch read the organizations' records of the second program, which had no mirror.
  The count is capped at 181 and is exact up to it: if a branch is cut at 181, it alone reaches the cap; otherwise every branch returned all its records, so the complete union is counted, a record of two branches once.
  It runs without JIT compilation and with its plan held to the indexes (`shared.pinned`, `PINNED`: the sequential scans are off for its statement only and allowed again before its transaction or savepoint ends).
  The named releases are read through the GIN index `subscription_use_orgs`, the pool's records through the partial index `subscription_use_pool` of the uses in the pool (hub migration `20261223182610_subscription_use_pool`).
  A branch's `LIMIT` counts the records that pass its conditions, not the rows it reads.
  The named releases: the bitmap collects every entry naming a served organization, and their rows are read until 181 of them pass the membership condition; a stale release, whose owner is no active member of the organization it names, is read, its record probed and its membership checked, and counts nothing, so stale releases are read without a bound.
  The pool's records: only the uses in the pool are read, until 181 of them are further records; no other use is read, however many there are.
  Measured on a one-core work VM with PostgreSQL 16, the statement's `EXPLAIN ANALYZE`: among 20,000 and 100,000 uses of an organization none of the served ones is, with 3 or 400 of them in the pool, the pool branch read 3 and 181 entries of `subscription_use_pool` and the named branch 52 entries of `subscription_use_orgs`, and the count executed in 0.79 to 1.05 ms.
  Without the pinned plan the planner scanned the whole table in both branches (it estimated 57% of the uses in the pool where 3 were), and with JIT compilation, which took 108 to 116 ms, the count took 108 to 124 ms; without JIT alone it took 1.7 and 8.5 ms at 20,000 and 100,000 uses.
  At 1,000 and 3,000 candidates the count read 181 records in its named branch and executed in 0.62 and 0.66 ms (0.54 ms at 179), measured on f07034e.
  With 1,000 and 3,000 stale releases naming an admin organization of a P at 180 candidates, measured on 7f71429, the count stayed 180, its named branch read 1,180 and 3,180 uses with as many probes and executed in 2.15 and 5.21 ms (0.62 ms without them).
  A new task of P took 42.5 to 57.9 and 57.5 to 74.8 ms by the hub's measure, 20 requests each (32.9 to 57.9 ms without them), every request within 100 ms.
  The request's two counts account for about 9 ms of that growth at 3,000; the rest is its other reads of the same uses, among them `shared.released_in`, which reads every use naming a served organization before its membership condition, as for the organizations' own sessions; V7 records it with the figures of each head measured.
  With the switch off every reader runs the former statements, the count included in none.
- The accounting of a use the hub already ordered (`admin_orgs` without `devices`, section 5) applies no verdict: it keeps the use a runner admitted, whatever the volume is now.
- The runner and the central relay read no count: they admit only what the hub orders, and the hub orders nothing of a withheld P's admin organizations; their admission check (section 4) is unchanged.
- P's owner sees the verdict in `GET /v1/orgs/{org}/quotas` (`admin_private {state, bound}`, `served` or `withheld`), named only while the switch is on and the rule names organizations for P.
  A change of P's verdict is logged once per hub process (`admin_private_withheld`, `admin_private_served_again`, with P's ID and the count up to the bound), never once per request.
  The log follows one organization-level observation: the readings without a device (`admin_orgs` without a device, `admin_orgs_of`, `admin_private_of`), which count one set of organizations for P whatever device asks (`ON_ORG_DEVICE`).
  The decision's reading with a device counts the organizations of that device, which can differ between the devices of P; it applies its verdict and is never logged (`shared.withheld` with `note` false).
  So sessions of P on two devices that reach different organizations never make the log alternate while nothing changes, and the verdict the log names is the one the quotas show.
  The compare-and-set of the last verdict is atomic in the process (`shared._NOTED_LOCK`, held for no statement), so concurrent first observations of one verdict log it once.
  Only a count the call read is noted, under a stamp taken when it was asked; a count kept in a pass of `decide_again` is not noted again.
  The stamps order observations by when their counts were asked, not by the snapshots the statements read, so two overlapping counts can log one transient change; the log decides nothing and serves nothing.
- With the bound enforced, the overrun at 1,000 candidates cannot be reached while the switch is on: a P above 180 candidates gets only its own accesses.
  What is measured is a P at 180 candidates (the timing file's estate), at 179 and at 181 (`test_a_new_task_just_below_and_just_above_the_volume_bound_is_measured`), a withheld P at 1,000 and 3,000 candidates, and the count itself at those volumes; every request within 100 ms by the hub's measure apart from the single overruns recorded in V6, V7 and V33.
  The bound protects the time of one request; it limits nothing a person creates, and every release keeps serving the organization it names.

### 8. The private organization's own views and the hold by urgency

- The hold by urgency (ADR-1148) judges a session of P whose order names a subscription of X by X's figure (`agent_hub.models.access.figure_org`, `urgency.rule.Subject.figure_org`), so it is held and released as a session of X on the same subscription; the job `urgency.sweep` keeps X's figures for that (`urgency.store.live_figures`).
- Only the figure is X's: the hold is P's like every hold of a session of P - `hub.urgency_hold.org_id` is P, the session's own organization.
  So every reader of the row puts it under P: `urgency_holds` of P's owner's `GET /v1/me/subscriptions/summary` (P's readable workgroups), `urgency_hold` of `GET /v1/tasks/{task}`, the attention state, and P's backup export (`ORG_ROWS`); none of them puts it under X or leaves it out.
  The live figure these readers show next to the hold is the one kept for the hold's organization, P's figure (below), which counts X's subscriptions; with no subscription of P's own and one organization X it is X's figure, otherwise it may differ from the one that begins and ends the hold, whose value at the hold stays in the row (`free_percent`, `measured_at`).
- P's own views follow what its sessions may use, for P's owner only and never the other way: `GET /v1/orgs/{org}/quotas` (the operator's subscriptions granted through X) and the figure of P (`summary.org_rows`).
  The health state of a configured organization (`agent_hub.health.subscriptions.scope_waiting`) is no such view (#2282): it counts only the records the organization owns itself, never another organization's or a member's release, so P's state counts nothing of X, with the switch on as off.
- X's views keep counting P's use under P (the costs and value of ADR-1164, the usage per hour).

## Consequences

- **A member's release of a personal subscription to X now also serves the private workspaces of X's active admins, without the member naming them.**
  The sealed use still names X only; the runner admits P through the admin's role in its verified logs.
  A member who does not want that withdraws the release for X.
- X's organization subscriptions, its operator's pool and its members' releases are used up faster by the admins' private work, and that use counts in X's quotas and limits like the use of X's sessions; P is billed for its own sessions as before.
- The hosted orchestrator's use of an organization's subscription is now kept in `hub.subscription_usage` where its owner is an active admin of that organization; where the owner is only a member it is still dropped (an existing gap of ADR-320 that this decision does not close).
- Roll-out: hub first; an older runner does not announce `model.admin_private`, so its device gets no such order and nothing changes for the sessions on it, also with the switch on (section 4); a device serves the private organization's sessions on X's subscriptions from its runner's update on.
  Where the switch `admin_private_accesses` is on is decided in `src/agent_hub/features.json` alone (CONTRIBUTING.md, "Switching a feature on or off is a one-line change").
- The volume a private organization may reach is bounded in code (section 7a): above 180 candidates - further subscriptions released for it and its admin organizations together, and their records of the second program - it is withheld and gets only its own accesses, so the switch needs no condition of an environment to be on.
  180 is the largest volume at which the calls that run the decision were measured serving it.
  Switching it on in an environment is a one-line change of its own in `src/agent_hub/features.json`.
  The read-only statement below shows an environment's largest private organizations by the same definition as `shared.CANDIDATES`, run against that environment's database: per private organization of the rule (`shared.PAIRS`), the further subscriptions the rule of `shared.released_in` releases for it and its admin organizations.
  It leaves out the device conditions of the decision (`ON_DEVICE`) and counts every record whose use releases the operator's pool, so it counts at least as many as any reading counts, which counts only the organizations it retained (section 7a).
  It counts the records of both programs; a session reads those of its own program, so the sum is an upper bound for either kind of session.
  A row above 180 names a private organization the bound withholds wherever its readings retain all of those organizations; option C (#1963) is the repair that lets such a volume be served.

```sql
WITH pairs AS (
  SELECT DISTINCT o.id AS private_org, a.org_id AS admin_org
  FROM hub.org o
  JOIN hub.org_member p ON p.org_id = o.id AND p.kind = 'user' AND p.removed_seq IS NULL
  JOIN hub.org_member a ON a.principal_id = p.principal_id AND a.kind = 'user' AND a.role = 'admin'
    AND a.removed_seq IS NULL AND a.org_id <> o.id
  WHERE o.private AND NOT EXISTS (
    SELECT 1 FROM hub.org_member m WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL
      AND m.principal_id <> p.principal_id)
), served AS (
  SELECT private_org, private_org AS org FROM pairs
  UNION SELECT private_org, admin_org FROM pairs
), released AS (
  SELECT s.private_org, c.id
  FROM served s
  JOIN hub.subscription_use u ON u.orgs ? s.org::text OR u.pool
  JOIN hub.credential c ON c.id = u.credential_id AND c.kind IN ('claude_subscription', 'openai_subscription')
    AND NOT (c.is_primary AND c.owner_kind = 'user')
  WHERE u.pool OR c.owner_id = s.org OR EXISTS (
    SELECT 1 FROM hub.org_member m WHERE m.principal_id = c.owner_id AND m.org_id = s.org AND m.removed_seq IS NULL)
)
SELECT private_org, count(DISTINCT id) AS candidates
FROM released
GROUP BY private_org
ORDER BY candidates DESC
LIMIT 5;
```
