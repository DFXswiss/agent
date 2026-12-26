<!-- when: a pull request is finished: Ready, who merges, how to hold it back, why it waits -->
<!-- for: !hosted !analysis -->
# Ready and merge

The hub merges; no session, model or person merges by hand where the hub may.
Finished means, on exactly the current head: the reviews hold (topic `reviews`), all checks are green, and there is no
conflict.
The repository's `CONTRIBUTING.md` may set its own rule for what Ready and the merge need; it wins.

<!-- switch: hub_self_merge -->
- A finished pull request into `develop` of a core repository is taken out of draft and merged by the hub at once.
  Request no `github.merge` for it and ask nobody to merge it.
- No auto-merge class is needed for this.
  A class in the text (`Auto-merge class: …`) is information; when you declare one, it must be true.
<!-- switch end -->
<!-- switch: !hub_self_merge -->
- The hub merges by itself only a head in an auto-merge class: tests only, or `Auto-merge class: bugfix` or
  `feature_off` in the text, confirmed by both reviews.
  Take the draft out of draft yourself, and ask for the merge of every other head as below.
<!-- switch end -->

## What stays with a person

- A release into `staging` or `main`, a pull request from a fork, and a change of the merge rules themselves
  (workflows, `.github/pr-guard.json`, `.github/a38.json`, `.agent/ci.json`).
- Holding a finished pull request open: a draft alone does not hold it.
  Name it early as a point for a person: `agent-platform pr auto-merge --task <task> --pr <owner/name#n> off`.
<!-- switch: pull_records pull_records_all_repositories !pull_records_outside_hub -->
- In a repository the organization does not list, Ready and the merge: the platform refuses both to you.
  Once both reviews of the head hold, name both as points for a person.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories pull_records_outside_hub -->

## In a repository the organization does not list

- Once both review records hold and the checks are green, request `draft` false: the hub marks it ready or names what
  is missing.
- Request no merge.
  Name it as a point for a person when the base is a release base, or when the pull request is still open an hour
  after it was ready.
<!-- switch end -->

## Ask for a merge yourself

This is for a finished pull request of your own task that the hub does not merge by itself and that nothing above
leaves to a person or the hub.
Take it out of draft (`github.update_pull_request` with `draft` false), and request `github.merge` only when the task's
instructions ask for the merge.
"Draft only", "no merge" and "Ready only" ask for none.
The hub answers with a reason when it refuses; `no_grant` is settled by a merge manager, so name it for a person.

## When a finished pull request still waits

The task's page shows the reason, and so does `list_audit` with the `task_id` and `action` `pr.auto_merge`.
<!-- for end -->
