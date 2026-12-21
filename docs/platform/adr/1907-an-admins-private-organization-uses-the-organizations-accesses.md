# ADR-1907: An admin's private organization uses every access of the organizations its owner is an admin of

Status: Proposed (2026-12-21); amends [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) section 1 (the one rule) and section 3 (the runner's check), and [ADR-090](090-every-subscription-logged-in-centrally.md) section 3 (where a released subscription is used).

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-73](../KONZEPT.md#e-73), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A session of a person's own private organization uses every model access the person's tasks in an organization may use where the person is an active admin - the organization's own subscriptions, the members' subscriptions released to it and the operator's pool granted to it - with the same selection and the same limits.
  The hub, the runner and the central relay apply it through one rule each side, from the current membership; the use stays on the record that served it, with the private organization as the using organization.
  Behind the switch `admin_private_accesses` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-21

The owner ordered on 2026-12-21, verbatim:

> "Es darf keinen Unterschied geben zwischen Abos, die mir im DFX-Workspace zur Verfügung stehen, und Abos, die mir privat zur Verfügung stehen.
> (Gilt nur für mich als Admin, nicht für andere Teammitglieder, die nicht Admin sind.)
> Mein privater Workspace muss genau so Zugriff auf alle Abos im DFX-Workspace haben."

The coordinating session recorded the decisions of the same order on 2026-12-21: every access counts (the organization's own subscriptions, the operator's pool granted to it and the subscriptions members own personally and released to it), and the runner and the relay admit it through their own verified logs.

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
- The hosted orchestrator keeps its own rule (`pool_org`); a session that is the hosted orchestrator gets no organizations X on top.
- The same rule decides the model picker of P (`GET /v1/orgs/{org}/models`, `choice.shared_with`), the default access kind of a workgroup of P (`agent_hub.agents.defaults`), the occasions on which the hub decides again (`agent_hub.models.occasions`: a release or reading of X's record also looks at the waiting sessions of P) and the names an explanation shows (`agent_hub.models.explain`).
- These views have no device; they count an organization X only while at least one device assigned to a workgroup of P (`shared.IN_PRIVATE`) acts in X with an assigned workgroup there and announced `model.admin_private` (`shared.ON_ORG_DEVICE`) - the device condition of the decision for some device of P.
  So no view promises what no decision can keep: while no device of P can serve X, the picker of P does not offer X's pool, the default of a workgroup of P does not switch to `subscription` because of X, P's quotas, figure and health state count nothing of X, and no occasion of X wakes a session of P.
  The decision itself still asks the session's own device: a device of P that does not serve X while another device of P does gets no order on X's records.
- Every reader takes the switch from its own configuration and passes it on: a route the request's (`config.features`), a job the job's, the decision the configuration it is bound with (`agent_hub.scheduler.settings`, `Facts.admin_on`), without which no decision is made; so right after a start the views answer by their configuration and no decision is made before the binding.

### 3. The list

- `GET /v1/me/subscriptions` (`shared.usable_by`) and its summary need no change: the owner of P is an active member of every X, so the owner's list shows X's releases already.
- So what a session of P may be placed on is exactly what its only user's list shows (ADR-788 section 2 l).

### 4. The runner and the central relay

- The hub names the switch in the device state: `subscriptions.admin_private` (`contracts/changes/ADR-1907.md`).
- While it is true, the runner's check of an order (`model.ordered.entry`, the renewal of `model.gateways`) and the central relay (`relay.resolver.ExecutorResolver`) take, besides the session's own organization, every organization `agent_runner.model.hosted.admin_orgs` names.
- That function reads this device's verified logs only: the session's organization is private with the owner as its only active user member, and the owner is an active admin of the other organization, which this device acts in.
- The runner still requires the hub's row to release the record for that organization (`Pool.lists`), and both still require the sealed use to allow it (`sealed_allows`: named, or the pool by the rule of ADR-090 section 3); nothing else is widened.
- The relay checked the sealed use against the session's organization only and reads no rows; it now checks it against those organizations as well, with the same sealed-use rule.
- The field is named only while the switch is on; without it (also from an older hub) the runner and the relay check exactly as before.
- The runner of this change announces `model.admin_private` in `Agent-Features` (`agent_runner.sync.ws.FEATURES`, the existing capability report of ADR-060 decision 6).
  The hub orders an access of X to a session of P only on a device that announced it (section 2): an older runner would refuse such an order (`not_released` or `sealed_use`).
  The hub keeps a runner's refusal as a limit of the record on that device for every session (`runner_refused`, `agent_hub.models.limits`), so X's own sessions there would lose the record for five minutes with every new decision of the waiting session of P.
  The central relay is a runner as well: the sessions of a platform device whose runner announced `model.relay` reach their model through any central executor that announces `central.relay` (ADR-538 section 1), and an older executor checks the sealed use against the session's own organization only, answers `sealed_use` and reports `access_refused`, which the hub keeps the same way.
  So for such a device the hub orders an access of X only while every executor that announces `central.relay` and meets the minimum runner version announced `model.admin_private` too (`shared.RELAY_ADMITS`, part of `ON_DEVICE` and `ON_ORG_DEVICE`); an offline executor counts, since it takes sessions again once it is back.
  Only an executor that can still serve the relay counts: an active platform device certified at or before its newest central certificate (the condition of `agent_hub.central.store.executors`, read from `hub.device` and `hub.central_certificate`); a decertified or removed executor no longer holds the feature back.
  What differs from `executors` is that it verifies the certificate and the certification against the platform log under the root key, which no statement can; a stored certificate that no longer verifies would still hold the feature back, never give an order.
  A device without the feature, and a device of the relay while an older executor takes the relay, get exactly the orders they got before.
  The minimum runner version (E-89) is not raised: ADR-1299 asks for that when the hub needs something of the runner of its release, and here it needs nothing of an older runner or executor - raising it would instead stop all work on every older device, whatever the switch.
- A session of P runs only on a device that can open the record (`eligible_owners`): a member's record on a device eligible for that member's `CK`, an organization's record on a device that holds the organization's key.
  No key wrap changes.

### 5. Accounting

- The use stays on the record that served it: a `usage` item of a session of P on a record of X is kept in `hub.subscription_usage` (`agent_hub.subscriptions.outbox`: `UPSERT_SERVED` with P and its organizations X, `shared.admin_orgs`), with `credential_id` the record of X and `org_id` the session's organization P.
- The accounting reads the rule alone (`PAIRS`, the switch and the record's release in `UPSERT_SERVED`), not the device conditions of section 2 (`shared.admin_orgs` with `devices` false): a use the hub ordered and the runner admitted is kept even when a device or an executor changed since the order.
- Every other session, and every session while the switch is off, keeps the former statement and parameters (`UPSERT`, `tokens.RECORD`).
- So the record's figures, quota estimates and limits count the use exactly as one by a session of X, and P's own figures and its session billing (KOR-31) stay P's: no parallel structure.
- `hub.token_usage` names it `shared` for P (`agent_hub.subscriptions.tokens`, the same organizations).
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
- No index and no migration: the plans use the existing keys.
- Figures: the timing test `tests/platform/hub/models/test_admin_private_access_timing.py`, recorded in the pull request.
- At 1,000 released records the release statement of ADR-788 (`shared.RELEASED`) passed the JIT thresholds; its repair is a pull request of its own (#1930, merged before this one).
- The decision costs about 0.09 ms per candidate with warm signature checks and about 0.19 ms right after a restart (the verdict of each record, `agent_hub.subscriptions.verdict`), for a session of any organization alike; that cost is not changed here.
  The pull request #1942 (the dates of a reading parsed by their places, the signature checks made at the write and by a job outside the request), merged before this one, makes it cheaper: with it a new task of a private organization holds 100 ms at 3 admin organizations of 60 released subscriptions each (180 candidates), also at the volume of V7 (`docs/platform/hub-call-inventory.md`, V7).
  #1942 is no full repair: at 1,000 candidates - a private organization whose admin organizations together release 1,000 subscriptions, as 5 of 200 - the decision still passes 100 ms, right after a start before the job `subscriptions.warm_signatures` has run and in single warm requests.
  That case is part of the known violations V6, V7 and V33 of the calls that run the decision, kept as they are by the owner's decision of 2026-12-21 (option D on #1942); their repair is option C, the precomputed candidate lists of a pull request of its own (#1963).
  So what holds now: switching `admin_private_accesses` on keeps the bound for a private organization whose admin organizations together release as few subscriptions as measured (180); between that and 1,000 nothing is measured, and at 1,000 it does not hold.
  For such a volume option C (#1963) is the condition.

### 8. The private organization's own views and the hold by urgency

- The hold by urgency (ADR-1148) judges a session of P whose order names a subscription of X by X's figure (`agent_hub.models.access.figure_org`, `urgency.rule.Subject.figure_org`), so it is held and released as a session of X on the same subscription; the job `urgency.sweep` keeps X's figures for that (`urgency.store.live_figures`).
- Only the figure is X's: the hold is P's like every hold of a session of P - `hub.urgency_hold.org_id` is P, the session's own organization.
  So every reader of the row puts it under P: `urgency_holds` of P's owner's `GET /v1/me/subscriptions/summary` (P's readable workgroups), `urgency_hold` of `GET /v1/tasks/{task}`, the attention state, and P's backup export (`ORG_ROWS`); none of them puts it under X or leaves it out.
  The live figure these readers show next to the hold is the one kept for the hold's organization, P's figure (below), which counts X's subscriptions; with no subscription of P's own and one organization X it is X's figure, otherwise it may differ from the one that begins and ends the hold, whose value at the hold stays in the row (`free_percent`, `measured_at`).
- P's own views follow what its sessions may use, for P's owner only and never the other way: `GET /v1/orgs/{org}/quotas` (the operator's subscriptions granted through X), the figure of P (`summary.org_rows`) and the health state of a configured organization (`agent_hub.health.subscriptions.scope_waiting`).
- X's views keep counting P's use under P (the costs and value of ADR-1164, the usage per hour).

## Consequences

- **A member's release of a personal subscription to X now also serves the private workspaces of X's active admins, without the member naming them.**
  The sealed use still names X only; the runner admits P through the admin's role in its verified logs.
  A member who does not want that withdraws the release for X.
- X's organization subscriptions, its operator's pool and its members' releases are used up faster by the admins' private work, and that use counts in X's quotas and limits like the use of X's sessions; P is billed for its own sessions as before.
- The hosted orchestrator's use of an organization's subscription is now kept in `hub.subscription_usage` where its owner is an active admin of that organization; where the owner is only a member it is still dropped (an existing gap of ADR-320 that this decision does not close).
- Roll-out: hub first; an older runner does not announce `model.admin_private`, so its device gets no such order and nothing changes for the sessions on it, also with the switch on (section 4); a device serves the private organization's sessions on X's subscriptions from its runner's update on.
  Where the switch `admin_private_accesses` is on is decided in `src/agent_hub/features.json` alone (CONTRIBUTING.md, "Switching a feature on or off is a one-line change").
  Within 100 ms the switch is on only for private organizations below the volume section 7 names; beyond it the calls that run the decision stay the known violations V6, V7 and V33 until option C (#1963) is merged.
