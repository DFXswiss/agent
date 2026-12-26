<!-- when: a pull request is finished: Ready, who merges, how to hold it back, why it waits -->
# Ready and merge

The hub merges; no session, model or person merges by hand where the hub may.

<!-- switch: hub_self_merge -->
- A finished pull request into `develop` of a core repository is taken out of draft and merged by the hub at once.
  Request no `github.merge` for it and ask nobody to merge it; end your turn when your work is done.
- Finished means, on exactly the current head: both reviews without a merge blocker, all checks green, no conflict.
- Into `develop` of DFXswiss/agent, Review 1 and green checks are enough, also while your session still works.
  Run Review 2 of the same head all the same, and repair its findings in one follow-up pull request.
- No auto-merge class is needed for this.
  A class in the text (`Auto-merge class: …`) is information; when you declare one, it must be true.
<!-- switch end -->
<!-- switch: !hub_self_merge -->
- Take your finished draft out of draft (`github.update_pull_request` with `draft` false), then ask with
  `github.merge` when the task asks for the merge.
- The hub merges by itself only a head in an auto-merge class: tests only, or `Auto-merge class: bugfix` or
  `feature_off` in the text, confirmed by both reviews.
<!-- switch end -->

## What stays with a person

- A release into `staging` or `main`, a pull request from a fork, and a change of the merge rules themselves
  (workflows, `.github/pr-guard.json`, `.github/a38.json`, `.agent/ci.json`).
- Holding a finished pull request open: a draft alone does not hold it.
  Name it early as a point for a person: `agent-platform pr auto-merge --task <task> --pr <owner/name#n> off`.

## Outside the core repositories

<!-- switch: !pull_records_outside_hub -->
- Taking the pull request out of draft and merging it stay with a person, and the platform refuses both to you.
  Once both reviews of the head hold, name both as points for a person.
<!-- switch end -->
<!-- switch: pull_records_outside_hub -->
- Once both review records hold and the checks are green, request `draft` false: the hub marks it ready or names what
  is missing.
- Request no merge.
  Name it as a point for a person when the base is a release base, or when the pull request is still open an hour
  after it was ready.
<!-- switch end -->

## Ask for a merge yourself

`github.merge` is for the pull request of your own task that the hub does not merge by itself, and only when the
task's instructions ask for the merge.
"Draft only", "no merge" and "Ready only" ask for none.
The hub answers with a reason when it refuses; `no_grant` is settled by a merge manager, so name it for a person.

## When a finished pull request still waits

The task's page shows the reason, and so does `list_audit` with the `task_id` and `action` `pr.auto_merge`.
Settle what you can, and name the rest for a person in one line.
