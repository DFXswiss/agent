# Runbook: removing a model from the catalog

Scope: what happens to stored values, tasks and sessions that still name a model once the model catalog of the first agent program no longer offers it, and what a person checks after such a removal.
The models of the relayed provider families (`src/agent_hub/agents/programs.py`, `FAMILY_MODELS`) are a table of their own and not in scope.
The first case is #2154, which took the two 5.6 models out of the catalog again (section 3); its pull request text was wrong in six points, which this runbook corrects.
Line numbers are those of `develop` at `4ef743ad6`.

## 1. What a removal changes

- The hub's catalog is `contracts/model-catalog.example.json`, which the release copies as the hub's `model-catalog.json` (`scripts/release/components.py:14`, `:170`; `AGENT_HUB_MODEL_CATALOG`, `src/agent_hub/config.py:67`, `:1021`).
- A runner carries its own copy, `src/agent_runner/model/model-catalog.json`.
- Each write of a model checks it against the hub's catalog at the time of the write, with its own rule:
  - a task's model (`PUT /v1/tasks/{task}/model`, `POST /v1/tasks`): offered by the catalog for some access kind or by a relayed family's table (`src/agent_hub/models/allowed.py:27-32`), then the task's pin:
    for `PUT` `pinning.check_model` (`src/agent_hub/agents/pinning.py:188-198`, `409 combination_fixed`), for `POST` `pinning.for_new_task` (`pinning.py:142`, `:146-147`; `defaults.checked`, `src/agent_hub/agents/defaults.py:175-176`; `400 request_invalid` at `/model_id`);
  - a person's settings: allowed for the person's access kind, any offered model for `auto` (`src/agent_hub/me/routes.py:360-371`);
  - an organization's task-handling models: offered by the catalog (`src/agent_hub/handling/settings.py:87-91`);
  - a workgroup default: a model of its combination (`src/agent_hub/agents/defaults.py:165-177`; `model_allowed`, `src/agent_hub/agents/combinations.py:190-198`).
- A removal rewrites no stored row: every value that named the model keeps naming it, and sections 4 to 7 say what each of them does then.
- A merge is no release of production: an operator releases a commit of `main` by hand after its approval ([platform-release.md](platform-release.md), section 0).

## 2. Steps after a removal

1. Find the interval in which each environment's hub and runner devices offered the model, by the release records of the hosts, not by the branches.
   `GET /v1/health` names only the commit an environment runs now ([platform-release.md](platform-release.md), section 0.1).
2. For every environment that ran a catalog with the model, count the stored values that name it now, with the hub's owner connection, read-only, the model's IDs in `removed`:

```sql
WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT 'hub.task.model_id' AS place, count(*) FROM hub.task WHERE model_id IN (SELECT model FROM removed)
UNION ALL SELECT 'hub.user_settings.model_id', count(*) FROM hub.user_settings
  WHERE model_id IN (SELECT model FROM removed)
UNION ALL SELECT 'hub.user_settings.subagent_model_id', count(*) FROM hub.user_settings
  WHERE subagent_model_id IN (SELECT model FROM removed)
UNION ALL SELECT 'hub.org_task_handling', count(*) FROM hub.org_task_handling
  WHERE orchestrator_model IN (SELECT model FROM removed) OR executor_model IN (SELECT model FROM removed)
     OR session_model IN (SELECT model FROM removed)
UNION ALL SELECT 'hub.wg_agent_default.model_id', count(*) FROM hub.wg_agent_default
  WHERE model_id IN (SELECT model FROM removed)
UNION ALL SELECT 'hub.session (not ended)', count(*) FROM hub.session
  WHERE state NOT IN ('stopped', 'failed')
    AND (model_id IN (SELECT model FROM removed) OR requested_model IN (SELECT model FROM removed)
      OR subagent_setting_model IN (SELECT model FROM removed) OR bound_model_id IN (SELECT model FROM removed));
```

3. For each place with a count above zero, list its rows by ID, read-only; the IDs name the person, organization, workgroup or task to act on:

```sql
WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT id, org_id, wg_id, owner_id, state, handling, model_id, model_by_role FROM hub.task
  WHERE model_id IN (SELECT model FROM removed) ORDER BY org_id, wg_id, id;

WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT user_id, model_access, model_id, subagent_model_id FROM hub.user_settings
  WHERE model_id IN (SELECT model FROM removed) OR subagent_model_id IN (SELECT model FROM removed) ORDER BY user_id;

WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT org_id, orchestrator_model, executor_model, session_model, set_by, set_at FROM hub.org_task_handling
  WHERE orchestrator_model IN (SELECT model FROM removed) OR executor_model IN (SELECT model FROM removed)
     OR session_model IN (SELECT model FROM removed) ORDER BY org_id;

WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT wg_id, org_id, agent_program, provider_family, access_kind, model_id, set_by, set_at FROM hub.wg_agent_default
  WHERE model_id IN (SELECT model FROM removed) ORDER BY org_id, wg_id;

WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT id, task_id, org_id, wg_id, owner_id, device_id, depth, state, model_id, requested_model,
       subagent_setting_model, bound_model_id FROM hub.session
  WHERE state NOT IN ('stopped', 'failed')
    AND (model_id IN (SELECT model FROM removed) OR requested_model IN (SELECT model FROM removed)
      OR subagent_setting_model IN (SELECT model FROM removed) OR bound_model_id IN (SELECT model FROM removed))
  ORDER BY org_id, task_id, id;
```

4. For the history, read the audit rows whose model fields name the model exactly (each field as its action's detail schema in `src/agent_hub/audit/detail_schemas.py` names it):

```sql
WITH removed(model) AS (VALUES ('<model id>'), ('<model id>'))
SELECT seq, at, action, actor_id, org_id, wg_id, task_id, target_id FROM hub.audit
WHERE at >= '<start of the interval>'
  AND ((action = 'task.model' AND detail ->> 'model_id' IN (SELECT model FROM removed))
    OR (action = 'settings.put' AND (detail ->> 'model_id' IN (SELECT model FROM removed)
                                     OR detail ->> 'subagent_model_id' IN (SELECT model FROM removed)))
    OR (action = 'org.task_handling' AND (detail ->> 'orchestrator_model' IN (SELECT model FROM removed)
                                          OR detail ->> 'executor_model' IN (SELECT model FROM removed)
                                          OR detail ->> 'session_model' IN (SELECT model FROM removed)))
    OR (action = 'workgroup.agent_default' AND detail ->> 'model_id' IN (SELECT model FROM removed)))
ORDER BY seq;
```

   The audit cannot establish everything:
   - `task.create` records no model (`src/agent_hub/tasks/service.py:348-367`; its schema, `detail_schemas.py:4417-4435`): the model a task was created with, chosen or inherited from a workgroup default, appears in no audit row; a task created with the model and changed later is found by neither query.
   - `org.task_handling` records only the fields that changed (`handling/settings.py:112-137`).
   - `settings.put` records `subagent_model_id` only while one is set or the request named the field (`me/routes.py:455-463`).
   - The model a `subagent.request` named is in no audit row of these actions.
   The counts of step 2 are the authority for what is stored now; the audit only helps to date it.
5. Answer each place found as its section says: a workgroup default first (section 6), because it refuses new tasks while the feature `multi_agent` is on.

The repository offers no operator command for this check; the queries are by hand.

## 3. The first case: #2154

- #2030 (squash `d5225b916`, 2026-12-22 19:05:32 UTC) added the two 5.6 models to the model catalog.
- #2154 (squash `b6c021b68` on `develop`, 2026-12-23 08:17:35 UTC) reverted it: both catalogs, `docs/platform/spec/12-billing.md` and three test files are back at their state before `d5225b916`, and `test_choice.py` is back at it with the lines of #1979; the price list of 2026-12-22 is removed.
- The second review of its head `05561792b9061c405c47e857802dbbbee822984e` found the diff exact and six points of the text wrong; the text of a merged pull request stays as it was, so this runbook holds the correction.

The interval (#2154 said that production, `main`, never held #2030; that is wrong):

- `staging` held both IDs from the release merge #2100 (`15b1ccc30`, 2026-12-22 20:24:04 UTC) to #2174 (`18696cac8`, 2026-12-23 09:39:33 UTC).
- `main` held both IDs from the release #2112 (`09d8d5c9f`, 2026-12-23 08:13:21 UTC) to the release #2199 (`33291816f`, 2026-12-23 09:41:18 UTC), 1 h 28 min.
- At `09d8d5c9f`, `contracts/model-catalog.example.json:18-19`, `:39-40`, `:89` and `:100` name them.
- #2154 merged into `develop` at 08:17:35 UTC, four minutes after #2112 had brought #2030 to `main`.
- On 2026-12-23 after 09:41 UTC the production hub answered `GET /v1/health` with the commit `33291816f`, and its `GET /v1/config` named neither model.
- Whether `09d8d5c9f` ever ran as the production hub or on a production runner device cannot be read from the repository or from GitHub.
- Whether a stored production value names one of the two IDs cannot be read without the hub's database.

What a person must check for this case:

1. The operator's release record of the production host: whether a commit that holds `d5225b916` and not `b6c021b68` (for example `09d8d5c9f`) was released, and from when to when it ran.
2. The release record of the production runner devices for the same interval (the release command of [platform-release.md](platform-release.md) section 1, which lives in the operator's infrastructure repository).
3. Only if one of them ran such a commit, or for STG in its interval above: steps 2 to 4 of section 2 with `('claude-opus-5-6'), ('claude-sonnet-5-6')` and the start `2026-12-22 20:24:04+00`.
4. Whether a session used one of the two models; the hub's records tell attempted starts, reported states and ordered changes apart from recorded requests:
   - A session state row carries the session's `model_access` and `model_id` as stored after the transition (`src/agent_hub/sessions/transitions.py:326-338`).
   - `session.agent_starting` is an attempted start: a start can still fail or time out after it (`src/agent_runner/sessions/start.py:364-374`, `src/agent_runner/startguard/reconcile.py:1-23`).
   - `session.working` and `session.idle` are states the runner reported; the first `working` of a start follows the acceptance of its initial prompt (`reconcile.py:4-5`).
   - `session.model_switched` is a change the hub ordered, not a use: `from_model` and `to_model` name its direction, and the cause `model_unavailable` records a wait for an access to the model, with the same model on both sides (`src/agent_hub/models/moves.py:1-19`, `:119-130`).
   - Their schemas: `src/agent_hub/audit/detail_schemas.py:3708-3715`, `:4189-4195`, `:3869-3876` and `:3903-3924`.

```sql
WITH removed(model) AS (VALUES ('claude-opus-5-6'), ('claude-sonnet-5-6'))
SELECT seq, at, action, org_id, wg_id, task_id, session_id, device_id,
       detail ->> 'model_access' AS model_access, detail ->> 'model_id' AS model_id,
       detail ->> 'from_access' AS from_access, detail ->> 'from_model' AS from_model,
       detail ->> 'to_access' AS to_access, detail ->> 'to_model' AS to_model, detail ->> 'cause' AS cause
FROM hub.audit
WHERE at >= '2026-12-22 20:24:04+00'
  AND ((action IN ('session.agent_starting', 'session.working', 'session.idle')
        AND detail ->> 'model_id' IN (SELECT model FROM removed))
    OR (action = 'session.model_switched' AND (detail ->> 'from_model' IN (SELECT model FROM removed)
                                               OR detail ->> 'to_model' IN (SELECT model FROM removed))))
ORDER BY seq;
```

   Recorded requests are the rows of `hub.token_usage` with positive `requests` (`src/agent_hub/db/migrations/20261212095519_token_usage.sql:30-44`).
   Their attribution is limited: a row's `model_id` is the model of the usage item, else the session's, else empty (`:18`), so a row whose item named no model shows the session's model, not necessarily the model of the request.
   Read-only, from the five-minute slot of the start:

```sql
WITH removed(model) AS (VALUES ('claude-opus-5-6'), ('claude-sonnet-5-6'))
SELECT slot, session_id, org_id, user_id, access, model_id, requests, input_tokens, output_tokens, cost_micro_usd
FROM hub.token_usage
WHERE slot >= '2026-12-22 20:20:00+00' AND requests > 0 AND model_id IN (SELECT model FROM removed)
ORDER BY slot, session_id;
```

   No audit row alone shows that a request ran on the model; the usage rows count requests, with the attribution above.

The overlap with #1979 (#2154 said that no `develop` commit after `d5225b916` touched the eight files; that is wrong for one file):

- #1979 (`4d245f6bc`, 2026-12-23 00:10:19 UTC) added the test `test_a_member_without_an_own_record_may_choose_the_organizations_subscription_of_the_second_program` to `tests/platform/hub/models/test_choice.py` (33 lines, now `test_choice.py:197`).
- The squash `b6c021b68` removed only the six lines #2030 had added there; #1979's test survived unchanged.
- So that file is the state before `d5225b916` plus #1979's lines, not byte-identical to it.

Sections 4 to 7 correct the other four points; each holds for every later removal as well.

## 4. A task's model

- `PUT /v1/tasks/{task}/model` with a removed ID of the first program's catalog is `400 params_invalid` at `/model_id` for every task, pinned or not.
- `set_task_model` runs the general check (`src/agent_hub/models/choice.py:126`, `allowed.py:27-32`) before the pin's check (`choice.py:128`).
- `409 combination_fixed` (`pinning.py:197-198`) is only for a model that check accepts and that lies outside the task's combination; #2154 named it for the pinned case, which is wrong.
- Clearing the model (null) always passes (`allowed.py:31`; `model_allowed`, `combinations.py:194-195`).
- A stored task model is a person's choice (`model_by_role` false: the person's, or the model of the workgroup default the task was created with) or a role preference the hub stored (`model_by_role` true, ADR-1012 section 4).
- Only a person's choice is required, and only for a session whose decision takes the task's model (`REQUIRED_MODEL`, `src/agent_hub/models/access.py:1186-1196`; `DECIDED_MODEL`, `:1208-1215`):
  - a session bound to a model runs that model, whatever the task names;
  - a child's own requested model, and then the owner's subagent setting it took, come before the task's model;
  - a role preference is never required, and the decision falls back as for the owner's default.
- For a session whose decision requires the removed model the hub's order names no access, apart from the kept orders of section 7; a new decision gives it no wait (section 7) and is `model_access_unavailable` without an effective pin and `combination_unavailable` with the detail `credential` with an effective pin (`order_of`, `access.py:621-624`; `_pinned_order`, `:2429-2439`; `pinning.effective`, `pinning.py:176-185`), whether or not its task has read production logs.
- What that order does to a session that has started or runs is section 7.
- Tests: `test_a_pinned_task_refuses_a_model_the_catalog_no_longer_offers_before_its_pin` and `test_the_combination_never_changes_and_the_model_stays_inside_it`, both in `tests/platform/hub/models/test_pinned.py`.

## 5. The stored subagent model setting

- #2154 said the setting is required for every new child; that is wrong.
- A new child takes `hub.user_settings.subagent_model_id` only when nothing else names its model (`setting_model`, `src/agent_hub/operations/children.py:95-110`, used at `:131` and `:164`).
- It takes none when its `subagent.request` named a model, when the hub chose the organization's executor model for it (`requested_model`), and for every child of a task handled by `orchestrator`.
- A child that took it keeps it (`hub.session.subagent_setting_model`) and decides for it as a required model while it is not bound (`SETTING_MODEL`, `REQUIRED_MODEL`, `access.py:1171-1196`).
- With a removed ID the hub's order for such a child names no access, with the reasons and exceptions of section 7; its start fails with the reason of that order (`src/agent_runner/model/ordered.py:353-357`).
- The way around it: the request names its own `model_id` (one the checks of the request accept), or the person clears or changes the setting.
- The setting cannot be written with a removed ID again (`me/routes.py:360-371`, `400 params_invalid` at `/subagent_model_id`).
- Tests that pin it, in `tests/platform/hub/models/test_subagent_model.py`: `test_the_model_of_the_request_wins_over_the_subagent_setting`, `test_the_setting_is_read_for_the_owner_of_the_task`, `test_a_task_handled_by_an_orchestrator_takes_nothing_from_the_setting` and `test_a_subagent_setting_no_access_serves_gives_no_access_and_never_another_model`.
- The pinned reason is pinned by `test_an_access_kind_without_a_record_fails_with_credential` in `test_pinned.py`.

## 6. The workgroup default and the other stored defaults

#2154's inventory missed the workgroup default.

- `hub.wg_agent_default.model_id` is checked only when an admin sets it (`checked` and `set_default`, `defaults.py:165-177`, `:180-230`).
- `defaults.of` reads it back without a check (`defaults.py:73-81`), and `defaults.within` gives it to a new task (`defaults.py:128-140`).
- A new task reads the default only through `pinning.for_new_task`, which the hub calls only while the feature `multi_agent` is on (`src/agent_hub/tasks/service.py:719-731`); its configuration per environment is `src/agent_hub/features.json`.
- While the feature is off, a new task gets no pin and no default, and only the model its request names is checked against the catalog (`service.py:718`, `:732-733`).
- While it is on:
  - a new task that names no combination and no model takes the default, and `pinning.for_new_task` refuses it with `400 request_invalid` at `/model_id` (`pinning.py:143-147`); no task is created;
  - that holds for a new task of the web or the agent tool and for a captured task or an analysis while the default's program is the first or the second (`limited`);
  - a window of the agent tool and a task handled by an orchestrator session (`window`, `first_only`) inherit only a default of the first program; for another program's default they take the creator's current access without a model (`pinning.py:134`, `defaults.py:136-140`);
  - a request that names its own `model_id` replaces the default's model (`pinning.py:145`); it passes only when that model is one of the default's combination (`pinning.py:146-147`) and passes the general check of a task's model.
- The hosted orchestrator is never pinned and not affected (`pinning.py:130-133`).
- The reset: an admin of the workgroup's organization who also writes in the workgroup sets the default again without the model.
- By the route: `PUT /v1/workgroups/{wg}/agent-default` with the same `agent_program`, `provider_family` and `access_kind` and `model_id` null.
- By the agent tool: `agent-platform wg agent-default set --wg <wg> --program <program> --family <family> --access <kind>` without `--model`.
- The reset is audited as `workgroup.agent_default`; no route deletes the row (rule E-66).
- After the reset a new task has no chosen model, and what it gets depends on the task (`_role_model`, `src/agent_hub/tasks/service.py:404-431`, called at `:591-598`; `start_model`, `src/agent_hub/handling/task.py:81-96`):
  - a task that gets its main session now takes the role model of its handling, stored with `model_by_role` true, where its combination allows it and while task handling is on;
  - a captured task takes it only with its first agent (`on_first_start`, `handling/task.py:99-122`);
  - an analysis and the task of the hosted orchestrator never take one;
  - a task handled as `todo` has no role model until its first agent makes it `session`.
- Test: `test_a_default_whose_model_left_the_catalog_refuses_new_tasks_until_an_admin_resets_it` in `test_pinned.py`.
- The personal default, `hub.user_settings.model_id` (read for `GET /v1/orgs/{org}/models` at `src/agent_hub/models/choice.py:529-533`), is a preference and never required (`REQUIRED_MODEL` names only the request's, the setting's and the task's model), so the decision falls back to the default of the access kind.
- A write of the personal settings that names the removed `model_id` again is refused at `/model_id` (`me/routes.py:360-371`).
- The organization's task-handling models (`hub.org_task_handling`, answered by `GET /v1/orgs/{org}/task-handling`, `handling/settings.py:76-84`) are role models.
- A role model is stored on a task as a preference (`model_by_role` true): for a pinned task only where its combination allows it (`fits`, `handling/settings.py:150-156`), for a task without an effective pin unchecked; as a preference it blocks no session.
- A write of the task-handling setting checks all three models (`handling/settings.py:87-91`): while one names a removed model, an admin changes no field without replacing it.

## 7. A running session bound to a removed model

#2154 said such a session passes one more request and then fails with `model_access_unavailable`; the real conditions are these.

- A session is bound to its model for its life (`hub.session.bound_model_id`, `access.py:102-109`), and the hub decides for that model as a required model (`DECIDED_MODEL`, `access.py:1208-1215`), never for another.
- The release of the hub alone changes nothing for it: the hub decides a live session again only on one of the occasions below (`src/agent_hub/models/occasions.py:1-56`).
  Every order of a session comes from `decide` (`access.py:1973`), which only `decide_placed` (`:2662-2688`, called at `:2679`) and `decide_again` (`:2702-2756`, called at `:2739`) call; the callers of those two are the complete list, and a session whose order stays the same gets no new one (`:2715-2721`):
  - writes, each leaving a row of `hub.access_pending` that is decided right after the answer, or by the job `models.access_pending` (`pending.decide`, `src/agent_hub/models/pending.py:275-318`; its sessions by `asked`, `:241-261`):
    a change of the owner's access, fallback or model setting, for the owner's live sessions with an order (`src/agent_hub/me/routes.py:431-434`; `owner_sessions`, `occasions.py:143-145`);
    the task's consent or model, for the task's live sessions with an order (`src/agent_hub/models/routes.py:68`, `:117`; `task_sessions`, `occasions.py:148-150`);
    a stored or removed own record, for its owner's live sessions with an order (`src/agent_hub/credentials/routes.py:287`, `:310`, `:467`; `occasions.py:218`);
    a stored or removed further subscription (`src/agent_hub/subscriptions/routes.py:162`, called at `:377`, `:398`, `:497`, `:676`), for its owner's live sessions with an order, every live session whose carried-out order names that record, and the live sessions that wait or have no access in each organization the record is released for, whoever owns them (`credential_sessions`, `occasions.py:199-232`, the sessions at `:218-221`; `limits.sessions_on`, `src/agent_hub/models/limits.py:1081-1088`; `_waiting_for`, `occasions.py:235-245`);
  - a device's push, through the same rows: an observation, an answered request that ended a block, or a refusal its runner reported, and a new reading of an access - each for the live sessions whose carried-out order names the access concerned (a reading: those on an access it shows used up or freed of a limit, else those that wait on it; a refused reading of the owner's own subscription: those that wait on it; a refusal: the refused session alone) (`_again`, `src/agent_hub/models/outbox.py:162`, called at `:183`, `:248`, `:346`, `:364`, `:383`);
    and a new reading or an answered request that ended a block, for the live sessions without an access that the access may serve and whose order would change (`_serve`, `outbox.py:194`, called at `:184`, `:384`; `serving`, `occasions.py:275-287`);
  - the periodic job (`review`, `occasions.py:290-336`), for the live sessions whose wait has ended, those on a subscription of the organization, those without an access, and those whose carried-out order names an access with a limit that holds and is not older than the order (`_DUE`, `occasions.py:123-126`; `limits.undecided`, `limits.py:1118-1125`), each only where its order would change (`occasions.py:305`);
  - a device's first announcement that its runner carries out the access orders, for its live sessions without an order or with an order that names an access and that no runner carried out (`UNADOPTED`, `adopt`, `access.py:2759-2776`; `src/agent_hub/stream/presence.py:149-153`), on any access;
  - the urgency: a change of the task's urgency (`src/agent_hub/urgency/task_fields.py:45`), or a hold by urgency that a decision inside a request or a device push would begin or end and left for after the answer (`access.py:2016-2020`), for the task's live main sessions placed on a device (`on_changed_work`, `src/agent_hub/urgency/signals.py:39-43`, `:60-86`); and while the urgency switch is off, the sessions of each task whose open holds the job ends (`switched_off`, `src/agent_hub/urgency/jobs.py:45-86`);
  - a placement, the first decision of the one session the hub places on a device: a main session (`src/agent_hub/sessions/lifecycle.py:69`), a new child (`src/agent_hub/operations/children.py:214`) and a waiting child attempt (`src/agent_hub/sessions/child_retry.py:270`, `:318`).
  - A session on its owner's own subscription, own API key or DFX access that meets none of these occasions keeps its order; the first announcement of its device decides again only for one without an order or whose order no runner carried out.
- At a decision no step serves the removed model: for a required model a step serves only when the catalog allows the model for its access kind (`Reader.serves`, `access.py:1699-1708`).
- An order without an access and without a wait is `model_access_unavailable` without an effective pin and `combination_unavailable` with the detail `credential` with an effective pin (`order_of`, `access.py:621-624`; `_pinned_order`, `:2429-2439`).
  A removed model gets that reason whether or not the task has read production logs: the walk marks production logs only for a step that would serve the session (`access.py:490-492`), and no step serves it (`:1708`).
- For a session whose decision requires the removed model the walk takes no step and records no release (`access.py:505-506`, `:511-512`), so a new decision never gives it a wait; a wait without an access is only a kept wait of the second exception below.
- Two exceptions keep the current order:
  - a session on its owner's own subscription keeps it while the provider refuses that subscription and no other access is allowed (`_holds`, `access.py:2559-2588`); the decision after the refusal ended takes the access away;
  - a session whose current order waits keeps that waiting order while the release it waits for has passed and its own offset has not, also when the new walk finds no access (`_spreading`, `access.py:590-599`, `:2319-2329`); only a decision past the offset can give the order without an access.
- A kept order that names an access is no order without an access, and the following points do not apply to it.
- The runner carries out an order without an access at its next refresh of the session (`refresh`, `src/agent_runner/model/gateways.py:676-686`; `_without_access`, `:326-339`):
  - a child whose order waits (for a removed model only a kept wait, above) keeps its gateway, unless the shared release it is bound to has ended, which takes its access away at once;
  - every other session gets the withdrawn credential (`_withdraw`, `gateways.py:589-602`).
- After the withdrawal a main session is paused instead of failed when `ordered.outcome` gives a wait or an access for its order (`_paused`, `gateways.py:605-636`).
  - `outcome` returns the wait of an order that waits before it checks whether the order names an access (`ordered.py:485-496`), so a main session whose kept order waits without an access gets a `wait` pause with the order's `until`.
  - For an order without an access and without a wait `outcome` gives nothing (`ordered.py:495-496`), so the main session is not paused.
- A session whose access was withdrawn and that is not paused - a child always (`gateways.py:613-614`), a main session as above or in a state that cannot be paused (`:620-623`) - fails with `model_access_unavailable`, also when the hub's order names `combination_unavailable` (`gateways.py:599`).
- A start or resume that tries an order without an access fails with the reason of the order (`ordered.py:353-357`).
- Until the access is taken away, the guest gateway admits each request only while the session holds a credential, its policy allows the model and the budget is not used up (`src/agent_guest/gateway.py:787-800`, else `503`, `400 model_not_allowed` or `429`).
- The policy is the one the runner provisioned with the credential and changes only when the runner provisions the session again; a runner's catalog that still names the model is no promise that the requests pass.

## 8. Open points for the owner

1. While the feature `multi_agent` is on, a workgroup default whose model the catalog no longer offers refuses every new task of the workgroup that inherits it, and nothing marks it: `GET /v1/workgroups/{wg}` shows the stored model as it is.
   Whether the hub should then fall back to the program's default model, or mark the default, is a decision of the owner; this runbook changes no behaviour.
2. A task-handling setting of an organization that names a removed model cannot be changed in any field until that model is replaced (section 6).
3. The repository has no operator command that lists stored values naming a model the catalog does not offer; the queries of section 2 are by hand.
4. For #2154, whether production ran a commit with the two 5.6 models, and whether a production value names one, is open until a person checks section 3.
