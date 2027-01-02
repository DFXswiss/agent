<!-- when: a pull request is finished: Ready, who merges, how to hold it back, why it waits -->
<!-- for: !hosted !analysis -->
# Ready and merge

The hub merges, by itself or because a session asked; no session merges by hand.
Finished means, on exactly the current head: the reviews hold (topic `reviews`), all checks are green, there is no
conflict, and no pull request it is stacked on is still open.
The repository's `CONTRIBUTING.md` may set its own rule for what Ready and the merge need; it wins.
What the platform refuses to you or leaves to a person you never wait for: name it in your last answer, with why.
A merge owner's pull request (`repo merge-owner`, ADR-695) the hub merges once finished, also without class or, in a
core repository, a task, unless another person's task pushed to it; off, draft hold, `waits_for`, freeze hold it.
Rules documents (`rules/`, root `CONTRIBUTING.md`, `REVIEW.md`, `AGENTS.md`) change in a pull request of their own, else
`rules_mixed`; whoever opened it, the hub merges it once an admin of the repository released its head (`rules_release`).

<!-- switch: hub_self_merge -->
## Into `develop` of a core repository

- When a task of an admin of the organization created the pull request, or an admin's merge order covers it, the hub
  takes it out of draft and merges it as soon as it is finished, also while your session still works.
  So push every commit of the change before the last review; request no `github.merge` and ask nobody to merge it.
- Every other pull request, except a released one of rules documents, waits `not_admin`, and a person merges it.
  Take it out of draft yourself once its reviews hold, unless an instruction says draft only.
- Where the hub lets Review 2 follow the merge (entry of `github.merge`), Review 1 and green checks decide Ready and,
  where reviews are records, the merge; a blocking defect of any review at the head holds both.
  When that is so says `docs/a38.md` of DFXswiss/agent, "Which reviews Ready and a merge need".
  Push all but heavy rows before Review 1; run Review 2 all the same and repair after the merge in a new pull request.
- No auto-merge class is needed; one the text declares (`Auto-merge class: …`) is information and must be true.
<!-- switch end -->
<!-- switch: !hub_self_merge -->
## Into `develop` of a core repository

- The hub merges by itself only a pull request that an admin's merge order covers, or one that a task of an admin of the
  organization created and whose head is in an auto-merge class.
  Else a person merges it, or you ask for the merge on instruction.
  The state `not_eligible` asks for no merge: without such an instruction say in your answer that it is not merged.
  The classes: tests only, or one line in the text, inside `<details>`, that both reviews confirm:
  `Auto-merge class: bugfix`, or `Auto-merge class: feature_off` with one line `Feature flag: <name>` per switch.
- Take a finished draft out of draft yourself, unless an instruction says draft only.
<!-- switch end -->

## What stays with a person

- A release into `main` (one into `staging` a local agent or the hosted orchestrator merges, never you), a pull request
  from a fork, a change in `.github/` or of merge rules (`.agent/ci.json`, guard, auto-merge code) but a merge owner's.
- Holding a finished pull request open: a draft alone does not hold it.
  When an instruction says draft only or no merge and the hub would merge it itself, only a person's opt-out holds it.
  No session can set that hold: set the pull request back to draft right away and say so in your last answer.
- On the pull request's page a person may merge past open conditions with their own GitHub account; you may not.
<!-- switch: pull_records pull_records_all_repositories !pull_records_outside_hub -->
- In a repository the organization does not list, Ready and the merge: the platform refuses both to you.
  Once both reviews of the head hold, your work on it is done.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories pull_records_outside_hub -->

## In a repository the organization does not list

- Once both review records hold and the checks are green, request `draft` false: the hub marks it ready or names what
  is missing; fix that or wait for the checks, and ask again.
  After `guard_sets_ready` ask no more, the repository's guard does it; after `not_coordinated`, `no_checks`,
  `draft_hold` or `hub_writer_unavailable` it stays a draft, and your work on it is done.
- Where GitHub can show no check (Actions is off, or no workflow runs for the pull request), both records stand in for
  the checks, and the hub marks it ready and merges it by itself, also after `ci_unread`, once it could read that.
- When another pull request has to merge first, name it in the line `Merge order` of `Depends on / conflicts with`, as
  `after #12` or `after owner/name#12`: only that line holds yours back, a sentence elsewhere does not.
- Request no merge: the hub may merge it itself, but tells you nothing when it does not.
  Say in your last answer that you did not merge it when it is still open an hour after it was ready, or its base is
  `main`, `master`, `staging` or not in `auto_merge.bases` of `.github/pr-guard.json` (default branch; none: `develop`).
<!-- switch end -->

## Ask for a merge yourself

This is for a finished pull request of your own task, out of draft, that the hub does not merge by itself, also one
that no admin's task created, and that "What stays with a person" does not name.
Request `github.merge` only when the task's instructions ask for the merge.
"Draft only", "no merge", "Ready only", a person's hold and an opt-out win over every state that would allow a merge.
After `no_grant` the merge stays undone: only an admin or a merge manager gives a grant.

## When a finished pull request still waits

A notice tells you when it merged or why GitHub refused it; what you cannot fix you name in your answer.
The reason stands on the task's page and in `list_audit` with the `task_id` and `action` `pr.auto_merge`.
Two stand on the page only: `workgroup_off` (the workgroup's auto-merge is off) and `no_merge_account`.
<!-- for end -->
