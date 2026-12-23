# Runbook: removing a model from the catalog

Scope: what happens to stored values, tasks and sessions that still name a model once the model catalog no longer offers it, and what a person checks after such a removal.
The first case is #2154, which took the two 5.6 models out of the catalog again (section 3); its pull request text was wrong in six points, which this runbook corrects.
Line numbers are those of `develop` at `4ef743ad6`.

## 1. What a removal changes

- The hub's catalog is `contracts/model-catalog.example.json`, which the release copies as the hub's `model-catalog.json` (`scripts/release/components.py:14`, `:170`; `AGENT_HUB_MODEL_CATALOG`, `src/agent_hub/config.py:67`, `:1021`).
- A runner carries its own copy, `src/agent_runner/model/model-catalog.json`.
- A hub accepts a model only when its own catalog offers it, at the time of the write; it never checks a stored value again.
- So a removal leaves every stored value that names the model as it is; sections 4 to 7 say what each of them does then.
- A merge is no release of production: an operator releases a commit of `main` by hand after its approval ([platform-release.md](platform-release.md), section 0).

## 2. Steps after a removal

1. Find the interval in which each environment's hub and runner devices offered the model, by the release records of the hosts, not by the branches.
   `GET /v1/health` names only the commit an environment runs now ([platform-release.md](platform-release.md), section 0.1).
2. For every environment that ran a catalog with the model, read the stored values with the hub's owner connection, read-only, with the model's IDs in `removed`:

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

SELECT at, action, org_id, wg_id, task_id FROM hub.audit
WHERE at >= '<start of the interval>'
  AND action IN ('settings.put', 'task.model', 'task.create', 'org.task_handling', 'workgroup.agent_default')
  AND (detail::text LIKE '%<model id>%' OR detail::text LIKE '%<model id>%')
ORDER BY at;
```

3. Answer each place found as its section says: a workgroup default first (section 6), because it refuses new tasks.

The repository offers no operator command for this check; the query is by hand.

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
3. Only if one of them ran such a commit, or for STG in its interval above: the query of section 2 with `('claude-opus-5-6'), ('claude-sonnet-5-6')` and the start `2026-12-22 20:24:04+00`.

The overlap with #1979 (#2154 said that no `develop` commit after `d5225b916` touched the eight files; that is wrong for one file):

- #1979 (`4d245f6bc`, 2026-12-23 00:10:19 UTC) added the test `test_a_member_without_an_own_record_may_choose_the_organizations_subscription_of_the_second_program` to `tests/platform/hub/models/test_choice.py` (33 lines, now `test_choice.py:197`).
- The squash `b6c021b68` removed only the six lines #2030 had added there; #1979's test survived unchanged.
- So that file is the state before `d5225b916` plus #1979's lines, not byte-identical to it.

Sections 4 to 7 correct the other four points; each holds for every later removal as well.

## 4. Writing a removed model to a task

- `PUT /v1/tasks/{task}/model` with a removed ID is `400 params_invalid` at `/model_id` for every task, pinned or not.
- `set_task_model` runs the general check (`src/agent_hub/models/choice.py:126`, `src/agent_hub/models/allowed.py:27-32`) before the pin's check (`choice.py:128`).
- `409 combination_fixed` (`src/agent_hub/agents/pinning.py:197-198`) is only for a model the catalog offers that lies outside the task's combination; #2154 named it for the pinned case, which is wrong.
- Clearing the model (null) always passes (`allowed.py:31`; `model_allowed`, `src/agent_hub/agents/combinations.py:194-195`).
- A stored value stays and counts as a required model (`REQUIRED_MODEL`, `src/agent_hub/models/access.py:1186-1190`) that no access serves.
- Such a session gets no access: `model_access_unavailable` without an effective pin, `combination_unavailable` with the detail `credential` with one (`_pinned_order`, `access.py:2429-2439`; `pinning.effective`, `pinning.py:176-185`).
- Tests: `test_a_pinned_task_refuses_a_model_the_catalog_no_longer_offers_before_its_pin` and `test_the_combination_never_changes_and_the_model_stays_inside_it`, both in `tests/platform/hub/models/test_pinned.py`.

## 5. The stored subagent model setting

- #2154 said the setting is required for every new child; that is wrong.
- A new child takes `hub.user_settings.subagent_model_id` only when nothing else names its model (`setting_model`, `src/agent_hub/operations/children.py:95-110`, used at `:131` and `:164`).
- It takes none when its `subagent.request` named a model, when the hub chose the organization's executor model for it (`requested_model`), and for every child of a task handled by `orchestrator`.
- Only a child that took it keeps it (`hub.session.subagent_setting_model`) and decides for it as a required model (`SETTING_MODEL`, `REQUIRED_MODEL`, `access.py:1171-1190`).
- With a removed ID such a child gets no access: `model_access_unavailable` without an effective pin, `combination_unavailable` with the detail `credential` with one (`_pinned_order`).
- The way around it: the request names its own `model_id`, or the person clears or changes the setting.
- The setting cannot be written with a removed ID again (`src/agent_hub/me/routes.py:360-371`, `400 params_invalid` at `/subagent_model_id`).
- Tests that pin it, in `tests/platform/hub/models/test_subagent_model.py`: `test_the_model_of_the_request_wins_over_the_subagent_setting`, `test_the_setting_is_read_for_the_owner_of_the_task`, `test_a_task_handled_by_an_orchestrator_takes_nothing_from_the_setting` and `test_a_subagent_setting_no_access_serves_gives_no_access_and_never_another_model`.
- The pinned reason is pinned by `test_an_access_kind_without_a_record_fails_with_credential` in `test_pinned.py`.

## 6. The workgroup default and the other stored defaults

#2154's inventory missed the workgroup default.

- `hub.wg_agent_default.model_id` is checked only when an admin sets it (`checked` and `set_default`, `src/agent_hub/agents/defaults.py:165-177`, `:180-230`).
- `defaults.of` reads it back without a check (`defaults.py:73-81`), and `defaults.within` gives it to a new task (`defaults.py:128-140`).
- The feature `multi_agent` is on in every environment (`src/agent_hub/features.json:52-58`).
- So a new task that names no combination and no model takes the default, and `pinning.for_new_task` refuses it with `400 request_invalid` at `/model_id` (`pinning.py:143-147`); no task is created.
- That holds for every new task of the workgroup that inherits the default: a task of the web or the agent tool and a captured task or an analysis while the default's program is the first or the second (`limited`).
- A window of the agent tool and a task handled by an orchestrator session (`window`, `first_only`) inherit only a default of the first program; for another program's default they take the creator's current access without a model (`pinning.py:134`, `defaults.py:136-140`).
- The hosted orchestrator is never pinned and not affected (`pinning.py:130-133`).
- A request that names its own `model_id` replaces the default's model (`pinning.py:145`) and is not refused.
- The reset: an admin of the workgroup's organization who also writes in the workgroup sets the default again without the model.
- By the route: `PUT /v1/workgroups/{wg}/agent-default` with the same `agent_program`, `provider_family` and `access_kind` and `model_id` null.
- By the agent tool: `agent-platform wg agent-default set --wg <wg> --program <program> --family <family> --access <kind>` without `--model`.
- The reset is audited as `workgroup.agent_default`; no route deletes the row (rule E-66).
- A new task after the reset takes the role model of its handling where its combination allows it, as with the migrated default.
- Test: `test_a_default_whose_model_left_the_catalog_refuses_new_tasks_until_an_admin_resets_it` in `test_pinned.py`.
- The personal default, `hub.user_settings.model_id` (read for `GET /v1/orgs/{org}/models` at `src/agent_hub/models/choice.py:529-533`), is a preference and never required (`REQUIRED_MODEL` names only the request's, the setting's and the task's model), so a session falls back to the default of its access kind.
- A write of the personal settings that names the removed `model_id` again is refused at `/model_id` (`me/routes.py:360-371`).
- The organization's task-handling models (`hub.org_task_handling`, answered by `GET /v1/orgs/{org}/task-handling`, `src/agent_hub/handling/settings.py:76-84`) are role models.
- A role model is stored on a task as a preference (`model_by_role`) and only where the task's combination allows it (`settings.py:16-20`), so it blocks nothing.
- A write of the task-handling setting checks all three models (`settings.py:87-91`): while one names a removed model, an admin changes no field without replacing it.

## 7. A running session bound to a removed model

#2154 said such a session passes one more request and then fails with `model_access_unavailable`; the real conditions are these.

- A session is bound to its model for its life (`hub.session.bound_model_id`, `access.py:102-109`), and the hub decides for that model as a required model (`DECIDED_MODEL`, `access.py:1208-1212`), never for another.
- The release of the hub alone changes nothing for it: the hub decides a running session again only at an occasion, its own writes, its periodic job, an observation of a limit or a refused order (`decide_again`, `access.py:2702`; `agent_hub.models.occasions`).
- At that decision no step serves the removed model, and the order names no access: `model_access_unavailable` without an effective pin, `combination_unavailable` with the detail `credential` with one (`_pinned_order`).
- Exception: a session on its owner's own subscription keeps its current order while the provider refuses that subscription and no other access is allowed (`_holds`, `access.py:2559-2588`); it loses it at the first decision after the refusal ended.
- The runner carries out an order without an access (`src/agent_runner/model/gateways.py:326-339`): a child whose order waits keeps its gateway, every other session loses it.
- A later start or resume fails with the order's reason (`src/agent_runner/model/ordered.py:353-357`).
- Until then the guest gateway admits each request only while the policy its runner provisioned allows the model (`src/agent_guest/gateway.py:787-800`, else `400 model_not_allowed`).
- That policy changes only when the runner provisions the session's credential again; a runner whose own catalog still offers the model lets the requests pass.

## 8. Open points for the owner

1. A workgroup default whose model the catalog no longer offers refuses every new task of the workgroup that inherits it, and nothing marks it: `GET /v1/workgroups/{wg}` shows the stored model as it is.
   Whether the hub should then fall back to the program's default model, or mark the default, is a decision of the owner; this runbook changes no behaviour.
2. A task-handling setting of an organization that names a removed model cannot be changed in any field until that model is replaced (section 6).
3. The repository has no operator command that lists stored values naming a model the catalog does not offer; the query of section 2 is by hand.
4. For #2154, whether production ran a commit with the two 5.6 models, and whether a production value names one, is open until a person checks section 3.
