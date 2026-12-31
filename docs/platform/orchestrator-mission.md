# The mission of a user's orchestrators and what each duty needs

A user's local orchestrator and their hosted orchestrator have the same mission ([ADR-2807](adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md), [E-91](KONZEPT.md#e-91)).
This file lists each duty of the mission with the rights and tools it needs, what the hosted orchestrator had before ADR-2807, and what closes the gap.

- `op <type>` is an operation type of the built-in profile `orchestrator` (`agent_hub.profiles.model.ORCHESTRATOR_OPERATIONS`).
- `tool <command>` is a command of the agent tool that runs in the hosted orchestrator's session, as it runs for the user's local agents.

`tests/platform/hub/agents/test_orchestrator_mission.py` holds this file: a duty that lacks one of its needs fails, and so does a duty that is missing here.
The mission text, the repository list and the standing instructions of a user are the user's own content and never stand in this repository.

## Duties

### D1: Know the open pull requests and tasks

- Duty: know every open pull request of the user's repository list, the user's own pull requests elsewhere, and every open task of the user's organizations.
- Needs: `op github.list_pull_requests`, `op github.get_pull_request`, `op github.list_repositories`, `tool pr list`, `tool pr show`, `tool org list`, `tool task list`, `tool task show`, `tool mission show`, `tool mission repositories add`, `tool mission repositories remove`
- Before: everything but the stored list of repositories.
- Closed by: the mission record.

### D2: Work in passes and wake on events

- Duty: start a pass without a prompt of the user, and at once when a watched task goes idle, asks, fails or stops.
- Needs: `tool task overview`, `tool mission watch add`, `tool mission watch remove`, `tool mission watch list`, `tool mission passes show`
- Before: woken only by a prompt of the user or a notice of a monitor.
- Closed by: passes and wakes the hub runs; no prompt reaches the session before its tool is restored ([#2811](https://github.com/DFXswiss/agent/pull/2811)).

### D3: Red checks on develop or staging

- Duty: find the cause, wake the responsible task, or create one with a full specification.
- Needs: `op github.get_checks`, `op github.get_job_logs`, `tool task prompt`, `tool task create`
- Before: complete; both reads take a branch as `ref`, so they answer the runs of `develop` and `staging`.
- Closed by: nothing to close.

### D4: Red, missing or old rows of the heavy runs on develop

- Duty: read the verdict on the rows and wake the responsible task, or create one that repairs or renews the row; never start a heavy suite in the CI ([ADR-4554](adr/4554-no-workflow-runs-a-heavy-suite.md)).
- Needs: `op github.get_checks`, `tool task prompt`, `tool task create`
- Before: a missing heavy suite was started on `develop`, `staging` and `main` with `workflow-run start`.
- Closed by: the hub's nightly measuring run, which renews the rows of `develop` ([ADR-2852](adr/2852-the-hub-measures-develop-every-night.md)).

### D5: Questions of tasks

- Duty: answer within the task's order, and pass on only what the user alone can decide.
- Needs: `tool task show`, `tool task follow`, `tool task prompt`
- Before: complete.
- Closed by: nothing to close.

### D6: Pull requests with red checks, a conflict or open findings

- Duty: wake the responsible task, never two tasks on one pull request, and leave alone what another session leads.
- Needs: `op github.get_pull_request`, `op github.list_reviews`, `op github.get_checks`, `tool pr show`, `tool task prompt`, `tool mission lead set`, `tool mission lead handover`, `tool mission lead end`, `tool mission lead list`
- Before: everything but the lead of a task and a pull request.
- Closed by: the leads, which the hub also checks before a write.

### D7: Merge blockers as a note on the pull request

- Duty: name the blocker, the head and what resolves it, with a new note only on a change; a comment only where the platform keeps no notes of the pull request.
- Needs: `op github.get_pull_request`, `op github.get_issue`, `op pull.note`, `op pull.note_list`, `op github.comment`
- Before: the two reads; no note and no comment.
- Closed by: ADR-2807 for the comment, [ADR-2925](adr/2925-notes-about-a-pull-request-stay-on-the-platform.md) for the notes.

### D8: Stuck tasks

- Duty: diagnose why a task does not go on, and stop, interrupt or instruct its session.
- Needs: `tool task overview`, `tool task show`, `tool session show`, `tool session stop`, `tool session interrupt`, `tool task prompt`
- Before: complete.
- Closed by: nothing to close.

### D9: Finished tasks

- Duty: close a task whose goal is reached.
- Needs: `tool task close`
- Before: complete.
- Closed by: nothing to close.

### D10: Merge finished pull requests into develop

- Duty: ask the hub to merge under the user's standing order, without asking for each one; the hub checks every condition at the current head and merges, never into a production branch.
- Needs: `tool pr merge`, `tool pr ready`, `tool merge list`, `tool merge show`
- Before: the commands; the rules asked for an order for each merge.
- Closed by: ADR-2807 (the rules take a standing order).

### D11: The label `ci`, the draft state and workflows a task cannot start

- Duty: set the label `ci` on a draft only after Review 1 stands at the current head, and start or re-run a workflow that a task cannot start.
- Needs: `op github.update_pull_request`, `op github.list_commits`, `tool workflow-run start`, `tool workflow-run rerun`
- Before: no write on a pull request.
- Closed by: ADR-2807 for labels and draft state, the action of the hub for workflows.

### D12: Issues

- Duty: open an issue and keep its state, title, text and labels current.
- Needs: `op github.list_issues`, `op github.get_issue`, `op github.create_issue`, `op github.update_issue`
- Before: the two reads.
- Closed by: ADR-2807.

### D13: State across passes, sessions and VM moves

- Duty: keep the watched tasks, nudges, open questions, a handover and the user's standing instructions.
- Needs: `tool mission show`, `tool mission set`, `tool mission instructions add`
- Before: nothing but the chat.
- Closed by: the mission record, sealed like the user's other content and shared by both orchestrators.

### D14: Never the same work twice

- Duty: run passes only while holding the claim, and see who holds it.
- Needs: `tool mission claim take`, `tool mission claim renew`, `tool mission claim handover`, `tool mission claim release`, `tool mission claim show`
- Before: nothing.
- Closed by: a claim with an expiry and a handover.

### D15: Report and ask

- Duty: report first the numbers, then only the changes and what needs the user, and ask one question at a time with a recommendation.
- Needs: `tool telegram ask`
- Before: complete; the report is the session's own answer.
- Closed by: nothing to close.

### D16: Pass on a release of rules documents

- Duty: on the user's own word for exactly one pull request at one head, pass on the user's release of a pull request that changes rules documents, never from a standing order.
- Needs: `op github.release_rules`, `op github.get_pull_request`, `tool pr release-rules`
- Before: nothing; the rule on rules documents did not exist.
- Closed by: [ADR-4767](adr/4767-rules-documents-change-alone-and-with-an-admins-release.md).

## Rights the mission does not need

- Production reads (`dfx.debug`, `loki.query`) stay with tasks.
  Every duty is judged from GitHub and the platform's own state; whether production causes a failure is an investigation, and a task does it.
  These reads return text customers typed, and a session that reads it and writes on GitHub would bring untrusted text and a public channel together.
- Commits, pushes, branches, pull requests, tests, work VMs, reviews and the operation `github.merge` stay with tasks and the hub.
- `github.rerun` and `github.workflow_dispatch` stay operations of a task session, which the hosted orchestrator does not have: for the pull request of its own task, and `github.rerun` outside the repositories the hub coordinates also for another run that is no release ([ADR-3800](adr/3800-re-run-of-workflow-runs-in-every-repository.md)).
