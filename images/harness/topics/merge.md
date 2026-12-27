<!-- when: a pull request is finished: Ready, who merges, how to hold it back, why it waits -->
<!-- for: !hosted !analysis -->
# Ready and merge

The hub merges, by itself or because a session asked; no session merges by hand.
Finished means, on exactly the current head: the reviews hold (topic `reviews`), all checks are green, there is no
conflict, and no pull request it is stacked on is still open.
The repository's `CONTRIBUTING.md` may set its own rule for what Ready and the merge need; it wins.
Where this topic names an open step, a subagent reports the point to its main agent instead.

<!-- switch: hub_self_merge -->
## Into `develop` of a core repository

- When a task of an admin of the organization created the pull request, or an admin's merge order covers it, the hub
  takes it out of draft and merges it as soon as it is finished, also while your session still works.
  So push every commit of the change before the last review; request no `github.merge` and ask nobody to merge it.
- Every other pull request waits with the reason `not_admin`, and a person merges it.
  Take it out of draft yourself once its reviews hold, unless an instruction says draft only.
  Request `github.merge` only when the task's instructions ask for the merge; else name it as a point for a person.
- Where the organization's setting lets Review 2 follow the merge (entry of `github.merge`), Review 1 and green checks
  alone decide Ready and, where reviews are records, the merge; a blocking defect of any review at the head holds both.
  Push all before Review 1; run Review 2 all the same and repair what it finds after the merge in a new pull request.
- No auto-merge class is needed; one the text declares (`Auto-merge class: …`) is information and must be true.
<!-- switch end -->
<!-- switch: !hub_self_merge -->
## Into `develop` of a core repository

- The hub merges by itself only a pull request that an admin's merge order covers, or one that a task of an admin of the
  organization created and whose head is in an auto-merge class.
  Else a person merges it, or you ask for the merge on instruction; when it waits `not_eligible`, ask without one too,
  unless an instruction says draft only, no merge or Ready only (an orchestrator session asks on instruction alone).
  The classes: tests only, or one line in the text, inside `<details>`, that both reviews confirm:
  `Auto-merge class: bugfix`, or `Auto-merge class: feature_off` with one line `Feature flag: <name>` per switch.
- Take a finished draft out of draft yourself, unless an instruction says draft only.
<!-- switch end -->

## What stays with a person

- A release into `main`, a pull request from a fork, a change of any file in `.github/`, and a change of the merge
  rules themselves (`.agent/ci.json`, the guard, the auto-merge code).
- A release into `staging` is an agent's merge, but not yours: `github.merge` refuses every release, and a locally
  connected agent merges it with `agent-platform merge request --release`.
  Name it as an open point.
- Holding a finished pull request open: a draft alone does not hold it.
  When an instruction says draft only or no merge and the hub would merge it by itself, hold it at once.
  The main session records an open step (`person.request`) with the reason `missing_access`, that a person sets
  `agent-platform pr auto-merge --task <task> --pr <owner/name#n> off`.
<!-- switch: pull_records pull_records_all_repositories !pull_records_outside_hub -->
- In a repository the organization does not list, Ready and the merge: the platform refuses both to you.
  Once both reviews of the head hold, the main session records Ready as an open step (`person.request`) with the reason
  `reserved_approval`, and names the merge as a point for a person.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories pull_records_outside_hub -->

## In a repository the organization does not list

- Once both review records hold and the checks are green, request `draft` false: the hub marks it ready or names what
  is missing; fix that or wait for the checks, and ask again.
  After `guard_sets_ready` ask no more, the repository's guard does it.
  After `not_coordinated`, `no_checks` or `draft_hold` a person marks it ready, after the first two also merges it:
  the main session records an open step (`person.request`) with the reason `reserved_approval`.
  After `hub_writer_unavailable` the main session records one (`person.request`) with the reason `missing_access`.
- Request no merge: the hub may merge it itself, but tells you nothing when it leaves it to a person.
  Name the merge as a point for a person when the base is `main`, `master` or `staging`, or is not in
  `auto_merge.bases` of `.github/pr-guard.json` on the default branch (`develop` where it lists none), or when the
  pull request is still open an hour after it was ready.
<!-- switch end -->

## Ask for a merge yourself

This is for a finished pull request of your own task, out of draft, that the hub does not merge by itself, also one
that no admin's task created, and that "What stays with a person" does not name.
Request `github.merge` only when the task's instructions ask for the merge.
"Draft only", "no merge", "Ready only", a person's hold and an opt-out win over every state that would allow a merge.
`no_grant` is settled by a merge manager, so name it for a person.

## When a finished pull request still waits

A notice tells you when it merged or why GitHub refused it; what only a person can give, name as a remaining point.
The reason stands on the task's page and in `list_audit` with the `task_id` and `action` `pr.auto_merge`.
Two stand on the page only: `workgroup_off` (the workgroup's auto-merge is off) and `no_merge_account`.
<!-- for end -->
