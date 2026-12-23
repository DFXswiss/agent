# ADR-1882: Review 2 prefers the second program's model once it is accepted, else the base's model

Status: Accepted (2026-12-21).
Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) (2026-12-21): the raise of the hub's minimum runner version to 7 is withdrawn; while the minimum is below 7, the preferred model takes effect only once the GitHub gates that read it no longer run on a runner.
Amended again by ADR-1932 (2026-12-21, WP-29c): the merge pre-check no longer reads it, and a runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), fails closed.
Amended on 2026-12-21 by the owner's decision on the subscription of the second program (section "Amendment of 2026-12-21: the organization's subscription"): decision 4 takes the organization's subscription of the family first, the task owner's own record after it.
Amended on 2026-12-22 (section "Amendment of 2026-12-22"): the runner judges no subagent's model; the hub's check H4b alone does.
Amended on 2026-12-23 by the owner's decision on the stored subscription of the second program (section "Amendment of 2026-12-23: held exactly like the first-program subscriptions"): the organization's record takes the one release and access rule of the organization's first-program subscriptions, at any time, and a person's own login of it moves to the organization without a new login.
Amended on 2026-12-23 (section "Amendment of 2026-12-23: the isolated review task"): a task that may not start the reviewer itself gets its Review 2 of the preferred model from an isolated review task of the hub; ADR-775 section 3 stays intact.
Amended by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The hand-back": the guard's order of a Review 2 of another model reaches a task in the working mode `coordinator` for a pull request it handed back.
Amended on 2026-12-23 by the owner's decision on the fallback (section "Amendment of 2026-12-23: Review 2 falls back to the base's model"): it replaces decision 1 as far as it forbids the base's model once the preferred one is decided, and decision 9.
Amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 3 (the model of Review 2) and, for one narrow case, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 6 (the pin of a task's sessions);
its amendment of 2026-12-21 also amends ADR-1027's amendment of 2026-12-14 point 2, the amendment of 2026-12-14 of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) and section 1 of [ADR-1892](1892-subscriptions-owned-by-an-organization.md);
builds on [ADR-021](021-single-agent-software-v1.md) (the attack-suite gate) and keeps [ADR-775](775-production-logs-through-the-hub.md) section 3.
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
   The child's access is the subscription of the program's family that the task's organization holds (amendment of 2026-12-21 below), else the task owner's own record of the family - the subscription where there is one, else the API key -, opened like that of any session of the program; no credential is copied.
   The hub refuses such a request with `combination_unavailable`, never with another model, when the task has read production logs (ADR-775 section 3: its sessions stay with Anthropic) or neither the organization nor the owner holds a record of the family.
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
   Replaced by the amendment of 2026-12-23 below.
   Only a program that is not accepted keeps the base's model.
   Once it is accepted, a review defect, a failed session, a missing record, a task that read production logs or no device with the program's runtime never selects the other model: the request is refused or waits with its reason, and the merge waits for a Review 2 of the preferred model.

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
   - `logs_read`: the task has read production logs ([ADR-775](775-production-logs-through-the-hub.md) section 3 holds: its sessions stay with Anthropic);
   - `credential`: neither the task's organization nor the task owner holds a record of the program's family;
   - `quota`: every subscription of the family the access walk would take (`agent_hub.models.access._program_order`: the organization's, then the owner's own) is used up by the access decision's own rule, and the owner holds no API key of the family;
   - used up means a limit the hub keeps of the subscription (used up, refused by its provider, or refusing the preferred model) or its newest reading; a free own subscription or an API key keeps the preferred model;
   - a record the reviewer's session cannot open when it starts (the organization's without a relay that serves it) is the access decision's to judge: a reviewer that gets no access before it works fails (`model_quota_exhausted`), and the parent's next request falls back with `start_failed`;
   - `start_failed`: a reviewer of the program for the task failed before it worked, within the hub's existing window of sessions that failed before they worked (`agent_hub.scheduler.health.START_WINDOW_SECONDS`, 30 minutes, reused);
   - `no_device`: no device takes the reviewer now (`agent_hub.operations.placement.device_for` finds none that announces the program's runtime and `capacity.move` with room), decided before the registration's checks judge the request;
   - `no_device` as well for the next attempt of a reviewer a device refused for lack of capacity, when no device of the program takes that attempt at its creation, also one held by the limit of refusals in a row (`agent_hub.sessions.child_retry.start`): the attempt is an ordinary child of the task on the base's model instead of one that waits for a device of the program.
3. **The hub decides, the device carries it out** ([ADR-820](820-a-device-decides-nothing.md)).
   On a fallback the registration starts the reviewer on the base's `review2_model` under the task's own pin, as an ordinary child of the task (`agent_hub.operations.register`, `_review_fallback` and `_child_placement`); its answer names that model (`child_model`), which the parent's runner starts the child with.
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
- The base's `review2_model` decision of a base whose program is not accepted, and every base without a preferred model, are unchanged.
- A pull request none of whose tasks has a fallback still needs a Review 2 of the preferred model once it is decided, and decision 8 still brings such a head to a new Review 2.

### Not covered

- A reviewer that started on the preferred model and fails during its review is no `start_failed` (it worked); its parent asks again, and the next request is decided anew.
- The fallback of a pull request is read from its task links: a task that reviews another task's pull request and fell back lets a Review 2 of the base's model count for that pull request.

## Amendment of 2026-12-21: the organization's subscription

### Defect

- Decision 4 gave the reviewer only the task owner's own record of the family (`agent_hub.agents.review_child.decide`, the loop over `access.has_record` of the owner; the access decision `program_step` reads only the owner's own record, and the runner's `_program_own` takes only the source `own`).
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
2. **Login.**
   An admin of the organization runs `agent-platform program login --org <org_id>`.
   The request `program.login` names the organization (`owner` in the sealed body, `org_id` in plaintext, `ORG_SUBSCRIPTION_KINDS` behind the switch `org_subscriptions`) and goes only to a valid central executor that holds `OCK` (E-95; `agent_hub.requests.store.ORG_CENTRAL_KINDS`, `org_device`; `GET /v1/me/devices?purpose=program_login&org=` lists only those).
   That executor stores the login with `PUT /v1/device/credentials/{org}/openai_subscription` answering the request (`writes_for`), sealed under the current epoch of `OCK`; the hub takes that write, and the read of the record (`GET /v1/device/credentials/{org}/openai_subscription`), from a valid central executor only.
   Renewal and quota reading are those of ADR-1892 section 6 as amended: the elected central executor renews it without a request (`renewal: true`; the hub refuses the renewal write of any other device) and reports its windows under the record.
3. **Use by every session of the organization.**
   A session pinned to the second program's family - the Review 2 reviewer of decision 4 and every session of a task pinned to the program - takes the record of the task's organization first (`access.org_program_step`).
   The record is released to the session by the rule of ADR-1892 section 6 as amended (E-95, `access.org_relayed`): the session's device takes the relay form (`relay.runs_relay`) and a central executor that serves the relay online holds the current epoch of `OCK`; the session's own device holding `OCK` releases nothing.
   The release of the organization's first-program subscriptions still reads the session's device until gate 3 of central-executor.md section 13.1 is built; this record, new with this amendment, takes the amended rule at once.
   It takes the task owner's own record of the same family and model only when the organization holds none, no such relay serves the session, or the organization's record is used up or refused.
   The fallback is no downgrade in the sense of decision 9: the model and the family stay, only the record changes, as a first-program session moves between its owner's own subscription and the organization's (ADR-818).
   The order is the organization's subscription (`source` `shared` with the record's ID), so the limits a session observes on it are kept under the record's ID (`limits.ACCESS_KEY`) and the marks of its reading under the organization's family key (`limits.own_key` with the organization).
   A reading of the organization's family key is applied to the record's key as well (`models.outbox.quota_read`): it ends a block of the record's current version and decides again for the record's sessions, as for every record of the organization.
   Such a session is no session of the first program's subscriptions of the organization: the hold by urgency never holds it by their figure (`access._subject` names no source for a session pinned to a further family).
   Its row of the decision log names no source (`access._logged_source`), so it is no moment they served again (`notifications.rules._SERVED`, the partial index `access_decision_served`) and ends no outage of them.
   The log row keeps the record's ID in `chosen`; the current order keeps `shared`, which the runner reads; no schema or index changes.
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
6. **The device's check of the request.**
   The runner lets the reviewer request of decision 4 through as the amendment of 2026-12-22 "the runner judges no subagent's model" below says.
   A `subagent.request` passes the runner with the form of its `model_id` checked only, under every profile, and the hub decides it in check H4b ([ADR-820](820-a-device-decides-nothing.md)); the device reads no Review 2 model for it.
   The first program's catalog gets no model of the second program.
7. **What stays.**
   No credential is copied to a session; the central executor opens the sealed record and injects it at the relay.
   ADR-775 section 3 holds unchanged: a task that has read production logs gets no reviewer and no session of the family, whichever record exists.
   The placement of the reviewer is unchanged: its candidates are the devices of the task's workgroup; none of them needs `OCK` (E-95), because the record reaches the reviewer only through the relay.
   While no relay of a central executor with `OCK` serves the session the organization's record is not usable until the next look (`RECHECK`): the session takes the owner's own record, else it gets the wait of an access that is not usable now (a reviewer that has not started fails with `model_quota_exhausted`, and its parent asks again).

### The existing own login

- The own login of the task owner stays until the organization's works; nothing deletes it.
- The organization's subscription is a new login (`agent-platform program login --org <org_id>`), not a move of the own record: a moved record would leave no fallback, and two copies of one login would share one refresh token, which the provider rotates with every renewal, so one copy would die at the other's renewal.
- Once a Review 2 has run on the organization's subscription (its order `shared`), the owner may remove the own login with `agent-platform credentials delete --kind openai_subscription`.

### Not covered

- After the device stores the organization's record, the open decisions of the organization's waiting sessions are made again by the periodic job (`agent_hub.models.occasions`), not at once in the write's transaction as for an owner's own record.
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
   `access._shared`, `access._served` and `access.org_program_step` (through `org_released`) call that one function; `org_relayed` is gone.
   When gate 3 brings the relay of [KONZEPT E-95](../KONZEPT.md#e-95), that change is made in `released_owners` for both, never for one of them alone.
   A refusal by the runner of the session's device bars the record for the session, as for every own and shared record (`limits.refused_by` with the session's device).
2. **Access on the device.**
   The runner of the session's device opens the organization's record with the organization's credential key, as it opens the organization's first-program subscriptions (`agent_runner.model.ordered._program_org` on the direct path for an order `shared` of the family).
   It opens only exactly the ordered record ID, else `unreadable`; never another record and never the owner's own (`model.gateways._ordered_entry` renews it in place).
   In the relay form nothing changes: the central executor opens it as before (`relay.resolver.ExecutorResolver._organization`).
   Every device that holds the organization's key re-reads the record on its change notice (`credentials.identities.refresh` with `cache.ORG_KINDS`), and the hub notices every such holder, as for every record of the organization (`credentials.notices.note_change` without the former `central_kinds`).
3. **Login, read, write and renewal.**
   An admin's `program.login` naming the organization goes to every device that holds the organization's key, as its `claude.login` (`requests.store.org_device`; `ORG_CENTRAL_KINDS` is gone, the runner's `CENTRAL_ORG_KINDS` is empty, `GET /v1/me/devices?purpose=program_login&org=` lists every key holder).
   `GET/PUT /v1/device/credentials/{org}/openai_subscription` take every device that holds the key (`holds`, `writes_for`); the renewal without a request is the elected device's (`renewal.measures_owner`), the one renewing party of the organization's first-program subscriptions.
   The reading of the family's quota stays as decided on 2026-12-22 (variant B, `usage.polling.reads_family`) for every owner of the family, a person or an organization: this decision does not touch it.
4. **The move without a new login.**
   `agent-platform subscriptions transfer --org <org_id> --program [--dry-run]` moves the person's one primary record of the kind to the organization's one primary record of it, by the job of ADR-1892 section 4 (`subscriptions.orgowned.PROGRAM_KINDS`).
   It keeps the record ID and seals the record again under the organization's newest epoch with the next version, updated in place - one record, so never two live copies of one login, whose refresh token the provider rotates.
   `--back --job <id>` is the way back by the same job, the dry run shows the record and moves nothing.
   A job towards an owner that holds a primary record of the kind already is `409 conflict` (`exists`).
   A renewal during the move: a renewal stored before the item's write is a newer version, so the hub refuses the write `version_conflict`, and the tool opens the renewed version and seals that one.
   The tool moves no login whose access token is renewed within `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` (`renewal_due` with `retry_after`), so no renewal can start between the read and the write and be lost to the former owner.
   The moved record keeps its reading (`subscription_quota` follows it); the person's sessions on the former own record are decided again after the item's write.
   This replaces the subsection "The existing own login" of the amendment of 2026-12-21 (a new login of the organization, the own login kept as a fallback): the owner chose the move.
5. **Display.**
   The list of the organization's subscriptions a member's sessions may use (`subscriptions.shared.usable_by`) names the organization's record beside its first-program subscriptions.
   So "My subscriptions" (`GET /v1/me/subscriptions` `shared`, `GET /v1/me/subscriptions/summary`) shows it to every member as a subscription of the organization (source `shared`, provider of the family), and never as the person's own subscription ("Dein ChatGPT-Abo", source `program`).
   The session page names it by its ID to such a member, as the organization's other subscriptions (`models.explain`); `agent-platform subscriptions org` lists it under the organization (`program_subscriptions`).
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

## Amendment of 2026-12-23: the isolated review task

### Defect

The hub decides the Review 2 model per base (decision 2), but whether a task may start that reviewer per task (decision 4).
Whenever the second says no, the task can never produce a Review 2 the merge accepts: a task that read production logs, a task whose organization and owner hold no record of the family, and a task for which no device takes the reviewer.
On 2026-12-23, after the release that made `gpt-6.3-astra` effective for `develop`, 12 tasks were refused this way (9 for the record, 3 for production logs; DFXswiss/intern#787).
The only way out was handwork: a person with a record of the family started the reviewer in a separate task with the pull request only.

### Owner's order (from the task's instruction)

Review 2 must work with `gpt-6.3-astra` for every task.
Never fall back to `claude-fable-5-2`, never weaken a merge gate: the merge rule binds the Review 2 to the head and the model, not to the task.
The owner's decision of 2026-12-23 on the record, verbatim: "das von mir hinterlegte gpt abo muss gleich hinterlegt sein wie die 77 claude abos".
The second program's subscription is the organization's, held, released and administered like its first-program subscriptions; a separate change carries that out.

### The three cases

- `credential_missing`: solved by the organization's record of the family (the owner's decision above and its separate change); with it decision 4 starts the reviewer directly as the task's child on that record, so this amendment adds nothing for it.
  Without the organization's record the reviewer stays refused; no person's own record stands in.
- `logs_read`: decision 4 refuses it for good (ADR-775 section 3); this amendment runs the Review 2 in an isolated review task.
- `no_device`: no device takes the child; this amendment runs the Review 2 in an isolated review task on any device of the workgroup that runs the program, also the parent's.

### Decision

Decision 9 holds unchanged: nothing selects the base's other model.
Decision 4 gains a second path, run by the hub itself (`agent_hub.reviewisolated`, behind the feature switch `review_isolated`):

1. **Order.**
   When the hub refuses a reviewer of a base's preferred model by decision 4 because the task read production logs (`logs_read`), or finds no device for it (`no_device`), it orders one isolated review per open pull request of a core repository linked to the task in a working role or by its title whose base decides exactly that model now and whose head has no counted Review 2 of it.
   A refusal for a missing record orders none.
   The order is a row of `hub.review_isolated` (migration `20261223113000_review_isolated`), once per pull request, head and model.
   Its facts come from the hub's own rows of the pull request (ADR-1137): repository, number, head, base and the model.
   Nothing of the registration's sealed parameters and nothing of the parent task is read or kept.
   The refusal of the registration itself stays as it is.
2. **Access.**
   The isolated review runs only on the organization's subscription record of the family (`access.org_record`), released like every session of the organization on that record.
   No person's own record serves it.
   Without the organization's record the row is refused `credential_missing`, the parent's session is told the next step (an admin stores the organization's subscription), and every later pass decides it again.
3. **Placement.**
   Any device the scheduler offers for the workgroup that runs the program (`load.decide` with the isolated task's pin), never bound to the parent's device.
   None: refused `no_device`, decided again by every later pass.
4. **The isolated task.**
   A new task of the parent's workgroup and owner, untitled, pinned to the program, its family and the access kind with the model as its chosen model; its main session is placed by the scheduler.
   Its sessions register only a narrow scope: the review reads of the review child (decision 4), one review subagent of exactly the model without a profile of its own, `github.comment` only as the A38 Review 2 of exactly the head with the model (never posted, point 5), and `task.complete`.
   No production data, mailbox, chat, vault, web request, laptop or other subagent.
   The task's own profile `review_isolated` (`task.agent_profile`) has the read reach `task`, and every session of the task inherits it, the reviewer included: the runner refuses `get_task_messages`, `get_task`, `list_tasks` and the whiteboards of any other task and of the workgroup (ADR-094 section 3).
   The hub refuses the same reads itself: a runner since the raise `PR-2221` names the reading session on `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` (`session`), and for a session of an isolated review task the hub answers any other task `404 not_found` and the task list `403 forbidden` (`reach`).
5. **The hand-over: the isolated task never posts.**
   The A38 guard counts only review comments of the pull request's author, and the platform refuses a review comment of another account ("review comment author is not the pull request author", DFXswiss/app#2344, a pull request a person opened from a fork with an own account); this rule is not loosened.
   So the isolated session registers `github.comment` of its A38 record as every review session does: its device's pre-check verifies the lanes' `Provider`, `Model` and `Model number` against the isolated task's own reviewer session (KONZEPT E-80) and names the record's facts in plaintext (`review_once`).
   The hub refuses that registration (`params_invalid`; nothing is posted) and keeps the facts - defects, `blocks_merge` and `record_digest` - only after it verified them itself: an A38 Review 2 of exactly the row's head and model, a subagent session of the isolated task that ran with that model (`hub.session.model_id`), and a digest; audit step `handed`.
   `record_digest` is the SHA-256 of the record's body without the white space around it, which the device's pre-check computes (`review_once.record_digest`, sent to a hub of `limits.api` 10).
   The hub keeps no text (KONZEPT E-67): the record itself stays the isolated session's last answer, sealed like every answer.
6. **The pull request's own task posts it.**
   The parent's session is told to read that answer (`get_task_messages` of the isolated task) and post it unchanged with `github.comment` and `"a38_review": true` under the pull request author's identity.
   Its device's E-80 check accepts the record's model only as attested by the hub for exactly that head (`handed_reviews` of `GET /v1/device/tasks/{task}`; runner raise `PR-2221`), and the hub accepts that registration only when its facts equal the kept ones for that head and model, the digest included; any other result or text is refused `params_invalid`.
   So the model attested for the head binds exactly the text the reviewer wrote, not only its numbers (KONZEPT E-80).
   The merge rule and the A38 guard then judge the comment like every other Review 2.
7. **Prompt and notices.**
   The hub writes every word of the isolated session's prompt from the row: the pull request, the head, the base, the model and the fixed review prompt of run 2 (`agent_hub.coordinator.texts.run_prompt`).
   It travels as a notice of the kind `pull`, which every runner of ADR-1316 P4 hands as a platform prompt.
   The parent's session gets notices of the same kind: the isolated task's ID (or the refusal with its reason and next step), the hand-over with the posting step, and the outcome: `posted`, `head_moved`, `pull_closed` or `session_ended` (the last only without a hand-over).
   The notices name only the pull request, the isolated task, the model and reason codes; no person is needed.
8. **Audit.**
   Every step is audited `pr.review_isolated {review_id, step, reason|access|outcome, number, model}` with the hub as actor; the isolated task's creation `task.create {origin: hub, captured: true}`.

### ADR-775 section 3 stays intact

ADR-775 section 3 keeps every session of a task that read production logs with Anthropic, also as a reviewer, because such a session may carry production data in its context.
The isolated task is another task: it never read production logs (it is new), its scope refuses `loki.query` and `dfx.debug`, and it receives no word of the parent's context.
Its sessions cannot read the parent either: the read reach `task` of the task's profile refuses every read of another task in the runner, and the hub refuses such a session the device reads of another task (point 4), so neither the parent's chat nor its whiteboard nor its task view reaches the reviewer.
The parent's sessions stay with their provider; nothing of the parent reaches a session of another provider, and nothing of the isolated session reaches the parent but the notices and the A38 review record, which names the pull request's code findings and no production data.
So the rule's reason - no production data in a session of another provider - holds, and no exception to it is made.

### What stays as strict as before

- The merge rule, the A38 guard and the Ready rule are unchanged: a Review 2 counts for exactly its head and model and only as the pull request author's comment; the isolated task never posts one.
- KONZEPT E-80 holds: the model of the posted record is checked against a session that ran with it - the isolated task's reviewer, verified by the hub at the hand-over - and the parent can post only exactly the handed result.
- Decision 9: no refusal, failure or missing record ever selects the base's other model.
- The parent's own review subagent is refused exactly as before.

### Limits

- A parent session that ended before its notice is listed never gets it; the row and its audit stay (KONZEPT E-66).
- The hub compares the facts the devices name (head, model, defects, `blocks_merge`, the record's digest), never the text, which it never reads; the record text travels as the isolated session's sealed answer.
- The chat and the whiteboards are device-held copies the hub cannot withhold from a device of the workgroup; for them the runner's read reach is the guard, and the hub's own refusal covers the task routes it answers.
- A parent on a runner before the raise `PR-2221` refuses the post in its own pre-check (no attested model); nothing is posted until its runner is updated.
- `tests/platform/hub/models/test_review_isolated.py` also covers a pull request a person opened from a fork with an own account: the isolated task's post stays refused, the pull request's own task posts exactly the handed record, and another result is refused.
- The switch `review_isolated` is on in `dev` and `local` and off in `stg` and `prd`; switching it on is a one-line change of `src/agent_hub/features.json`.
- `tests/platform/hub/models/test_review_isolated.py` fails when, for a base whose preferred model is in effect and an organization that holds the record, a task in any of the three cases gets no Review 2 path the platform starts.
  The paths are the reviewer as the task's child on the organization's record for `credential_missing` and the isolated review task for `logs_read` and `no_device`.
  The test also fails when one starts without the organization's record or a device, or with another model.
