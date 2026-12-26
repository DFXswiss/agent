# GitHub events the hub receives

GitHub tells the hub when something changes in a repository, and such a delivery costs no request of GitHub's rate limit.
This page lists every event the hub accepts, what each one says, which part of the platform uses it today and which periodic reads still ask GitHub instead.
The decisions are [ADR-798](adr/798-github-limit-never-holds-up-work.md) addendum 1 and [ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 3; this page only collects what they and the code say.
Where this page and the code differ, the code holds, and the page is corrected.

## How an event arrives

- GitHub sends each delivery to `POST /v1/github/webhooks` of the hub (ADR-798 A1.1).
- A hook belongs to one GitHub owner, and the hub accepts a delivery only when it speaks for the owner of the hook that signed it (ADR-798 A1.1 and A1.2).
- A delivery for an owner without a hook is refused and counted with the reason `owner` in `hub.github_delivery_count`.
- The hub stores the event, its action and its time in `hub.github_delivery`, and the routed fields (repository, head commit, pull request number, state) only sealed for the platform key (ADR-798 A1.3a).
- The central executors read the deliveries from the feed `GET /v1/device/github-events` after the content-free hint `github_events` (ADR-798 A1.3).

## The events

The hub accepts the events of `agent_hub.webhooks.deliveries.EVENTS` and answers every other event `ignored`.
The actions are those the hub received in production in the seven days up to 2026-12-21, with their number of deliveries (`hub.github_delivery`).
GitHub defines further actions for some events; the hub stores those the same way when they arrive.

| Event | Action | What it says | Deliveries |
|---|---|---|---|
| `pull_request` | `opened` | a pull request was opened | 1 092 |
| `pull_request` | `synchronize` | the head of a pull request moved | 7 616 |
| `pull_request` | `edited` | title, text or base branch changed | 4 154 |
| `pull_request` | `closed` | a pull request was merged or closed | 1 060 |
| `pull_request` | `reopened` | a closed pull request was opened again | 4 |
| `pull_request` | `ready_for_review` | a draft became ready for review | 972 |
| `pull_request` | `converted_to_draft` | a pull request became a draft again | 33 |
| `pull_request` | `labeled` | a label was set, for example `ci` | 1 010 |
| `pull_request` | `unlabeled` | a label was removed | 48 |
| `pull_request` | `review_requested` | a review was requested | 364 |
| `pull_request_review` | `submitted` | a review was submitted | 116 |
| `pull_request_review_comment` | `created` | a comment on a line of the diff was written | 1 |
| `issue_comment` | `created` | a comment was written on a pull request or an issue | 5 424 |
| `issue_comment` | `edited` | a comment was changed | 275 |
| `issue_comment` | `deleted` | a comment was deleted | 4 |
| `push` | none | commits were pushed to a branch, or a branch was deleted | 9 317 |
| `status` | none | a commit status was set | 5 447 |
| `check_run` | `created` | a check run of a commit was created | 75 757 |
| `check_run` | `completed` | a check run ended, with its conclusion | 75 787 |
| `check_suite` | `requested` | the checks of an app were requested for a commit | 8 148 |
| `check_suite` | `completed` | every check of an app ended for a commit | 40 136 |
| `workflow_run` | `requested` | a GitHub Actions workflow run was requested | 39 331 |
| `workflow_run` | `in_progress` | a workflow run started | 32 277 |
| `workflow_run` | `completed` | a workflow run ended | 39 576 |
| `issues` | `opened` | an issue was opened | 73 |
| `issues` | `closed` | an issue was closed | 41 |
| `issues` | `edited` | title or text of an issue changed | 14 |
| `issues` | `labeled` | a label was set on an issue | 30 |
| `issues` | `assigned` | an issue was assigned | 4 |
| `issues` | `status_changed` | the status field of an issue changed | 127 |
| `ping` | none | GitHub's test of a new hook | 0 |

The Review 1 and Review 2 comments of a pull request and a person's command `/agent-ci run` arrive as `issue_comment` `created`.

## Who uses an event today

Three parts of the platform take the deliveries.

- **The hub's pull reader** (`agent_hub.pulls.handoff`, ADR-1137 section 3) keeps the state of the pull requests of the core repositories; a `pull_request` delivery of any repository the installation reaches also writes its state on the named links of that pull request (`agent_hub.pulls.linked.from_delivery`, ADR-1316 D-2), and changes nothing else for another repository.
  A delivery that came through an `app` hook is not handed to the reader while `agent_hub.webhooks.relay.APP_HOOK_HANDOFF` is off (ADR-2032 S2), so it writes neither.
- **The central executor** (`agent_runner.github.events`, ADR-798 A1.4) ends the kept answers an event can change and wakes the sessions that wait for the checks of a commit.
- **The conflict watch** (`agent_runner.github.watch`, task `github_pr_watch`) starts its next tick early after an event, at least `KEEPER_MIN_S` (15 s) after the last one; the branch keeper that did so before left the runner with ADR-1316 P9a.

| Event | Hub's pull reader | Central executor | Conflict watch |
|---|---|---|---|
| `pull_request` | writes the pull request's fields at once, queues a read of it (not for an `app` hook, above) | nothing | early round |
| `pull_request_review` | queues a read of the pull request | nothing | nothing |
| `pull_request_review_comment` | queues a read of the pull request | nothing | nothing |
| `issue_comment` | queues a read of the pull request | nothing | nothing |
| `push` | writes the head of a listed branch, queues reads of the pull requests it touches | ends every kept answer of the repository | early round |
| `status` | writes the check row, queues a read when the CI state changed | ends the checks of the commit, wakes their waits | nothing |
| `check_run` `created`, `rerequested` | writes the check row, queues a read when the CI state changed | ends the checks of the commit, wakes their waits | nothing |
| `check_run` `completed` | writes the check row, queues a read when the CI state changed | ends and wakes only for a conclusion that is no success | nothing |
| `check_suite` | writes the check row, queues a read of every open pull request of the head when completed | ends the checks of the commit, wakes their waits | nothing |
| `workflow_run` | nothing | ends the checks of the commit, wakes their waits | nothing |
| `issues` | queues a read of the repository's open issues | nothing | nothing |
| `ping` | nothing | nothing | nothing |

Since 2026-12-23 (#2272) the central executor's `push` no longer ends the repository's own kept answer (`GET /repos/{r}`).

The hub's alarm `github_app_events` names the events of `EVENTS` a GitHub App's webhook does not send (`agent_hub.github_budgets.view.WANTED_EVENTS`, ADR-1051 section 5).
The fold of [ADR-1661](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) takes `pull_request`, `issue_comment`, `check_run`, `check_suite`, `workflow_run`, `status` and `push` into its view of a pull request (`agent_hub.prflow.events.KINDS`).

## What still asks GitHub on a timer

These jobs run whether or not an event came.
The events above report the same changes, so each of them can start from a delivery and keep a slow read only as the fallback for a delivery that never came.
They are coordination that [runner-coordination-inventory.md](runner-coordination-inventory.md) moves to the hub, in the packages named below.

| Job | Timer | Uses events today | Package |
|---|---|---|---|
| CI controller's poll (`agent_runner.ci.controller`) | `poll_seconds`, default 60 s | no | P11a |
| Conflict watch (`agent_runner.github.watch`, task `github_pr_watch`; the moved-target check left with P9b) | `events.TICK_S`, 120 s | only to start a tick early | P9 |
| Outcomes of pull requests (`agent_runner.contexts.outcomes`) | `ROUND_S`, 300 s | no | P8 |
| Wait for the checks of a commit (`github.get_checks` with `wait_seconds`) | 10 minutes while the owner's hook is live, else 60 s | yes, the timer is only the fallback | none |

The CI controller reads GitHub itself and takes no delivery: its module names "no webhook" as the decision of 2026-11-30.
Amended on 2026-12-22: the wait for the checks of a commit, which the table above gives no package, is part of package S10 of [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md).
Amended on 2026-12-22: [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md) proposes to reverse that decision in its package S10, and [github-request-inventory.md](github-request-inventory.md) lists every request to GitHub with the event that replaces it.
Each step of its poll asks for a change that an event of the table above reports:

| Step of the poll | Event that reports the same change |
|---|---|
| open pull requests, a moved head, draft and labels | `pull_request` |
| the Review 1 comment of a head | `issue_comment` `created` |
| a command `/agent-ci run` | `issue_comment` `created` |
| `.agent/ci.json` on the base branch | `push` to the base branch |
| the run of the gate workflow | `workflow_run` |
| the migration numbers of the open pull requests | `pull_request` and `push` to the base branch |
| commits a release rule's head is ahead of its base | `push` |

A step of a repository whose owner has no hook has no event to start from until that owner's hook exists.
