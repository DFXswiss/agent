# TASK-GLANCE – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
The owner's goal: a task link shows at a glance the task, its current state, its pull requests with the state of each, and for a merged pull request whether the change is on `develop`, `staging` or `main`.
It builds on ADR-1137 (the hub keeps the pull requests of the core repositories) and reads only the hub's own tables.
The route belongs to the feature switch `task_glance` (`src/agent_hub/features.json`); while it is off the route does not exist and its path answers `404 not_found`.

## API (`api/task-glance.request.json`, `api/task-glance.response.json`, `api/INDEX.json`)

- New route `GET /v1/tasks/{task}/glance` (`task:read`, read resource `task.glance`).
- It answers `404 not_found` for an unknown task and for one the caller may not read, as every task read does.
- One call, one database snapshot, no call to GitHub in the request path.
- `glance.task`, `glance.attention` and `glance.usage` are the objects of `GET /v1/tasks/{task}` (`task_row`, `attention_row`, `task_usage`).
- The title stays sealed: the client opens the event `task.title_event_id`, as it does for every task.
- `glance.state` is the one state word: `done` for a closed task, `failed` for a failed one, `unknown` for a resting one whose end the hub cannot prove (`agent_state` `unknown`, #4681), `working` while its agent works, `waiting` for every other open task.
  `glance.state_word` and `glance.wait` (ADR-4759, [TASK-WAITS.md](TASK-WAITS.md)) also name a task that goes on by itself (`pending`) and one the hub cannot tell of (`unknown`), with the cause and the beginning.
- `glance.state_since` is the attention record's `since`, else the task's `state_at`.
- `glance.last_step` is the task's newest operation (ID, type, state, time of its last change), null before the first one.
- `glance.waiting` names what a task in `waiting` with an attention record of the category `needs_decision` waits for: the reason, the next action, the operation and its type, and the sealed event with its text (`params_event_id`), which only the client opens.
- `glance.model_id` is the model of the task's main session, else the model chosen for the task, else null.
- `glance.subagents` holds the active and all subagents of the attention record.
- `glance.pulls` lists, newest first and at most 100, the pull requests of the core repositories whose responsible task this task is; `glance.pulls_total` counts them all.

### Which pull requests belong to the task

- A pull request belongs to the task when its responsible task of ADR-1137 section 6 is this task, the same task the pull request reads of ADR-1137 section 7 answer (`agent_hub.pulls.tasks`).
- The responsible task is the open task of its newest `hub.core_pull_task` row of role `created`, else the newest open task with a row in a working role (a `read`, `commented`, `reviewed`, `updated` or `merged` row alone never counts).
- Else it is the closed task of its newest `created` row, else the task of its newest title row, else the one task its stored title's prefix names.
- The title rule: a title that starts with the first eight hex digits of the task's ID and ` - ` names the task when exactly one task of the organization has those digits; `link` is `"title"` when the title rule named the task, else `"operation"`.

### A pull request

- `state` is `draft`, `open`, `merged` or `closed`, where `draft` is an open pull request marked draft.
- `review1` and `review2` are the review state of `hub.core_pull`; `done` is true when the newest review comment of that run names the current head and reports no defect.
- `ci` is the CI of the head; `mergeable` is `clean`, `conflict` or `unknown` (GitHub never computed one, or computes a new one for a newer head or base).
- `reverted_by` names a merged pull request of the same repository and base whose title is GitHub's revert title of this one (`Revert "<title>"`) and that was merged after it; null when the hub knows none.

### Stages

- A merged pull request lists the branches of its repository's release flow from its base on, in the order of `src/agent_hub/pulls/core_repos.json`, with the real branch names; an open or closed one lists none.
- A stage is `reached` when the change is contained in the branch, `outstanding` when the hub checked and it is not, and `unknown` with a `reason` when the hub cannot tell.
- The base branch is reached by the merge itself (`via: "merge"`).
- Every later branch is checked by the hub in the background, never in the request path, with its own read-only GitHub App (`via: "ancestor"` or `via: "release_pull"`, contracts of the stored rows in the migration `core_pull_stages`).
- `release_pull` names the release pull request that carried the change, or the open release pull request into the branch while the stage is outstanding.
- The hub knows no deployment of a branch; a stage says only that the change is contained in the branch.
- The background check takes the due pull requests by need: never checked first, then those whose branch head moved or whose branch got a newly stored release since the check, then the oldest check.
- An `unknown` stage is checked again after 30 minutes.
- An `outstanding` one is checked again when the head of its branch moved, or when the hub stored, after the check or less than a minute before it (a change row carries the time its hand-off started), the merge of a release pull request into its branch that was merged after the pull request (a squash- or rebase-merged release the check ran before the hub knew as merged).
- `checked_at` of a stage not reached is the time of its last check; the page shows it.
- The background check spends at most about 600 GraphQL points an hour of the App's budget: one pass every 150 seconds with at most 5 pull requests of at most 5 queries each.
  It runs only while the App's rate guard is `ok` and yields below 1,000 remaining points (`slow`) and while `throttled`, so the pull reader of ADR-1137 keeps its share (4,320 at 120 pushes an hour, 4,920 of 5,000 together).

Reasons of an unknown stage:

- `base_not_listed`: the pull request's base is not a branch of the repository's release flow.
- `reader_not_configured`: the hub has no GitHub App (ADR-1137 section 2).
- `throttled`: the App's rate budget holds every read until its reset.
- `not_installed`, `forbidden`, `alias_unmapped`: the repository's read error of ADR-1137 section 1.
- `compare_failed`: GitHub's comparison failed or answered something else.
- `merge_commit_unknown`: GitHub names no merge commit of the pull request.
- `history_rewritten`: the commit is no longer contained in the branch it was merged into.
- `carrier_unknown`: the change's commit is not contained in the branch, but the branch before reached it without a known carrier (or is unknown), so a squash- or rebase-merged release pull request may have carried it; the hub says `outstanding` only where it can know it.
- `not_checked`: the hub has not checked the stage yet.

## Audit (`audit/read.task.glance.json`, `enums/audit-actions.json`)

- New read action `read.task.glance` with an empty detail.

## Enums (`enums/ui-views.json`)

- The view type `other` adds the pattern `/o/:org/t/:task/pulls`, the full list of the pull requests of the task at a glance (calm pages ADR-796, C4).
- The list of view types does not change, so the hub's copy (`agent_hub.telemetry.views`) stays as it is.

## Producers and consumers

- The hub (`agent_hub.glance`) produces the answer.
- The web client reads it with `web/src/core/tasks/glance.ts`.
- The agent tool shows the same facts in `agent-platform task show` (`glance`).

> Extended by [ADR-1517.md](ADR-1517.md): `glance.state` adds the word `unknown`.
