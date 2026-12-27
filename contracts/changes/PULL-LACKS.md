# PULL-LACKS – what the pull request of a resting task still lacks

Contract change of [ADR-076](../../docs/platform/adr/076-situation-view-and-attention-categories.md) section 2, rule 6 (amendment of 2026-12-26).
A task showed "waiting for the merge" as soon as it rested with an open pull request of its own, also while that pull request was a draft, had no review or had a conflict.
Now `needs_decision/merge` says only that every open pull request of the task is finished and a person's merge is missing.
In every other case the record names what is missing, and the task waits for nobody's decision.

## Browser API

Producer: the hub; consumers: the web client and the agent tool.

- `enums/attention.json`: twelve reasons of the category `done` (appended): `pull_draft`, `pull_conflict`, `pull_checks_red`, `pull_review_defects`, `pull_review_missing`, `pull_checks_missing`, `pull_checks_running`, `pull_person`, `pull_held`, `pull_undecided`, `pull_unread`, `pull_hub_merge`.
  Their order is the distance from the merge: with several pull requests the record names the first.
- `api/objects.json#/$defs/attention_row`: `agent_state`, `since_kind` and `situation` add the word `pull`.
  A `done/pull_*` record has `agent_state` `pull`, `since_kind` `pull`, `overview` `no_agent`, `situation` `pull`, `work_state` `noagent` and no `next_action`; `waits_for` is the owner, as for `done/idle`, and only the overview `waiting` says that a step of that person is due.
- `api/objects.json#/$defs/attention_summary`: the required counter `open_pull`; `open_total` is the sum of ten situations.
- `api/objects.json#/$defs/task_counts`: the required key `pull` of `by_situation`.
- The filter `situation` takes `pull` in `api/me-tasks-counts.request.json`, `api/orgs-attention.request.json`, `api/orgs-tasks-counts.request.json` and `api/workgroup-tasks.request.json`.
  A saved view (`events/objects.json`) and the query field `situation` (`query/fields.json`) take it as well.

No name of a repository, number or person is in a record: the reason is a code.

Which case gives which reason says rule 6a of ADR-076.
It was completed on 2026-12-26 without a change of a schema: a pull request that only a person can merge is `merge`, a failed judgement of the migrations is `pull_checks_red`, and a pull request outside the core repositories is read from its review records.

## Fixtures

- `api/orgs-attention.response/valid/agent-states.json` holds a record `done/pull_review_missing`.
- Every fixture with the counters of the situations holds `open_pull` or `pull`.

## Rollout

The hub and the web client are released together, as for [ATTENTION-STATE.md](ATTENTION-STATE.md): the web client refuses a record or a counter without the new words.
`agent-platform` reads a hub without `open_pull` as before.
No migration: the reason of a record is a free code.
The job `attention.recheck` corrects the records of before within its first rounds after the deploy.
