# PULL-MERGE-HOLD – a pull request the hub holds is not called ready to merge

The decision and its reason are section 7 of [ADR-1869](../../docs/platform/adr/1869-e93-agent-db-authority-implementation.md).

## What changes

`merge_ready` said only that the reviews, the checks and GitHub's merge state of the row are clean.
Now it, and the class `merge_ready`, hold only while the hub's stored merge decision of this head holds nothing.
Otherwise the class is `waiting` and the new field `merge_hold` names the condition that holds the merge.

## `merge_hold`

`{kind, found: {code, values}}` or null (`common.json#/$defs/merge_hold`): one entry of the tree of the merge conditions ([HUB-MERGE-REQUESTS](HUB-MERGE-REQUESTS.md)) with the same words.

- `kind` is the condition, for example `all_checks`; `found` is what the hub found, for example `aggregate_earlier`.
- `same_commit` with `new_commit`: the hub has not judged this head yet.
- `fresh_facts` with `facts_waiting`: the pull request changed since the decision, or its facts are older than 10 minutes.
- `same_policy` with `policy_changed`: the decision follows another merge policy than the hub's present one.
- `no_freeze` with `frozen`: the organization's merges are frozen, also since the decision.
- `assessor` with `assessor_failed`: the assessment of this head failed.
- `assessor` with `assessor_unavailable` or `executor_unavailable`: the hub judges or merges nothing now, whatever the pull request.
- Facts older than 10 minutes, or older than a check of GitHub's merge commit that did not pass, name no blocker of before: they answer `facts_waiting` for every verdict.
- null: nothing holds it, its own class or state already says why it waits, or the hub merges nothing in its repository.

## Answers

- `GET /v1/orgs/{org}/pulls` and `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`: `merge_hold` beside `merge_ready`; the filters `class` and `merge_ready` take the same rule.
- `GET /v1/orgs/{org}/pulls/summary` and `GET /v1/orgs/{org}/github/{owner}`: no new field; the counts of the ones ready to merge leave out the held ones, and the page of an owner counts those as `review`.
- `GET /v1/orgs/{org}/pulls/open-all`: `merge_hold` beside `state`; a held pull request is `waiting`, never `ready`, and its next actor is `hub` where nobody else has its next step, or `person` where only a person can end the hold (a freeze, a closed gate, no executor).
- `GET /v1/tasks/{task}/glance`: `pulls[].merge_hold` beside `merge_ready`.

## Clients

- The field is optional in the schemas: a hub from before does not send it, and a client reads that as null.
- A client from before ignores the field and shows a held pull request as waiting.
- The web client shows one line, "Not ready to merge" with the condition and the finding, on the list of a repository, the page "Pull Requests" and the task at a glance.
- `agent-platform repo overview` prints `merge_hold` with each pull request.
