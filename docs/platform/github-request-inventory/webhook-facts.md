# GitHub webhook events and payloads: which delivery carries which fact

This file is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) and the plan [github-request-inventory.md](../github-request-inventory.md).
The sources were read on 2026-12-22, with the schema packages `@octokit/openapi-webhooks` 12.2.1, `@octokit/webhooks-examples` 7.6.1 and `@octokit/openapi` 24.0.0.

Every row states what a source says, not what is assumed.
A fact no source confirms stands in "Could not verify" with the query that settles it from the stored deliveries.
The numbered notes below each table quote the sentence of the source a row cites.

## Source keys

| Key | Source |
|---|---|
| `D-EV` | GitHub docs, "Webhook events and payloads", `docs.github.com/en/webhooks/webhook-events-and-payloads` |
| `D-BP` | GitHub docs, "Best practices for using webhooks" |
| `D-FAIL` | GitHub docs, "Handling failed webhook deliveries" |
| `D-RED` | GitHub docs, "Redelivering webhooks" |
| `D-VIEW` | GitHub docs, "Viewing webhook deliveries" |
| `D-TRB` | GitHub docs, "Troubleshooting webhooks" |
| `D-TYP` | GitHub docs, "Types of webhooks" |
| `D-DIS` | GitHub docs, "Disabling webhooks" |
| `R-ORG` | GitHub REST docs, "REST API endpoints for organization webhooks" |
| `R-APP` | GitHub REST docs, "REST API endpoints for GitHub App webhooks" |
| `R-PERM` | GitHub REST docs, "Permissions required for GitHub Apps" |
| `R-RATE` | GitHub REST docs, "Rate limits for the REST API" |
| `R-PULL` | GitHub REST docs, "REST API endpoints for pull requests" |
| `R-GIT` | GitHub REST docs, "Using the REST API to interact with your Git database" |
| `R-COMMIT` | GitHub REST docs, "REST API endpoints for commits" |
| `R-CHECK` | GitHub REST docs, "REST API endpoints for check runs" and "for check suites" |
| `G-PR` | GitHub GraphQL schema `docs.github.com/public/fpt/schema.docs.graphql`, type `PullRequest` |
| `S-WH` | `@octokit/openapi-webhooks` 12.2.1, `generated/api.github.com.json` |
| `S-EX` | `@octokit/webhooks-examples` 7.6.1, `api.github.com/index.json` |
| `S-API` | `@octokit/openapi` 24.0.0, `generated/api.github.com.json` |
| `P-EV` | this repository, `docs/platform/github-events.md` table "The events" and ADR-1937 sections 2 to 4 |

A schema name behind `S-WH`, such as `webhook-push`, is the JSON path `#/components/schemas/webhook-push` of that file.
A payload field `a.b` is the JSON path `properties/a/properties/b` below that schema, and `a[].b` goes through `items` of the array `a`.
A schema name behind `S-API` is the JSON path `#/components/schemas/<name>`, and a route is the JSON path `#/paths/<route>`.
The packages were unpacked and read as data only.

## A. Pull requests

The schema of an action is `webhook-pull-request-<action>` with dashes, for example `webhook-pull-request-ready-for-review`.

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| The 22 actions | `pull_request`, note 1 | `action` | complete list of documented actions | production received 10 of them | `D-EV`, `S-WH`, `P-EV` |
| Number | every action | `number`, `pull_request.number` | complete | nothing | `S-WH` `webhook-pull-request-opened` |
| Node ID and ID | every action | `pull_request.node_id`, `pull_request.id` | complete | nothing | `S-WH` `webhook-pull-request-opened` |
| Title and text | every action | `pull_request.title`, `pull_request.body` | complete, `body` may be null | no size bound documented, V6 | `S-WH` `webhook-pull-request-opened` |
| Author | every action | `pull_request.user.login`, `.id`, `.type`; `pull_request.author_association` | complete | nothing | `S-WH` `webhook-pull-request-opened` |
| Draft and state | every action | `pull_request.draft`, `pull_request.state` | complete, state is `open` or `closed` | nothing | `S-WH` `webhook-pull-request-opened` |
| Base | every action | `pull_request.base.ref`, `.sha`, `.repo`, `.user`, `.label` | complete at the time of the event | a later move of the base branch, cap 16 and section I | `S-WH` `webhook-pull-request-opened` |
| Head and fork | every action | `pull_request.head.ref`, `.sha`, `.repo.full_name`, `.repo.fork`, `.user` | complete | nothing | `S-WH` `webhook-pull-request-closed` |
| Labels | every action, `labeled`, `unlabeled` | `pull_request.labels[]`, `label` | complete | nothing | `S-WH` `webhook-pull-request-labeled` |
| Assignees | every action, `assigned`, `unassigned` | `pull_request.assignees[]`, `assignee` | complete | nothing | `S-WH` `webhook-pull-request-assigned` |
| Requested reviewers | every action, `review_requested`, `review_request_removed` | `pull_request.requested_reviewers[]`, `.requested_teams[]` | complete | nothing | `S-WH` `webhook-pull-request-review-requested` |
| Milestone | every action, `milestoned`, `demilestoned` | `pull_request.milestone` | complete, may be null | nothing | `S-WH` `webhook-pull-request-milestoned` |
| Merged | `closed`, note 2 | `pull_request.merged`, `.merged_at`, `.merged_by`, `.merge_commit_sha` | complete | nothing | `D-EV`, `S-WH` `webhook-pull-request-closed` |
| Times | every action | `pull_request.created_at`, `.updated_at`, `.closed_at`, `.merged_at` | complete | nothing | `S-WH` `webhook-pull-request-opened` |
| Auto-merge | every action, `auto_merge_enabled`, `auto_merge_disabled` | `pull_request.auto_merge.enabled_by`, `.merge_method`, `.commit_title`, `.commit_message` | complete, null when off | nothing | `S-WH` `webhook-pull-request-auto-merge-enabled` |
| Sizes | every action | `pull_request.additions`, `.deletions`, `.changed_files`, `.commits` | counts only | the file list and the commit list, section I | `S-WH` `webhook-pull-request-opened` |
| Comment counts | every action | `pull_request.comments`, `.review_comments` | counts only | the comments arrive as their own events | `S-WH` `webhook-pull-request-opened` |
| Title or text changed | `edited`, note 3 | `changes.title.from`, `changes.body.from` | complete, previous value only | the new value is in `pull_request` | `S-WH` `webhook-pull-request-edited` |
| Base branch changed | `edited`, note 3 | `changes.base.ref.from`, `changes.base.sha.from` | complete | nothing | `S-WH` `webhook-pull-request-edited` |
| Head moved | `synchronize`, note 4 | `before`, `after` | complete | whether it was a force push, cap 15 | `S-WH` `webhook-pull-request-synchronize` |
| Force push | `push` only | `forced` of the `push` payload | complete for the branch | join `push.after` to `pull_request.head.sha` | `S-WH` `webhook-push` |
| Ready or draft | `ready_for_review`, `converted_to_draft` | `pull_request.draft` | complete | nothing | `S-WH`, `P-EV` |
| Merge queue | `enqueued`, `dequeued` | `dequeued` adds `reason` | complete | the queue position is in no payload | `S-WH` `webhook-pull-request-dequeued` |
| Mergeability | every action | `pull_request.mergeable`, `.mergeable_state`, `.rebaseable` | present, null or `unknown` after a change, note 5 | the computed value, cap 16 and V11 | `S-WH`, `S-EX`, `R-PULL` |
| Mergeability computed | none | none | no event exists | the docs tell a client to poll, notes 6 and 7 | `R-PULL`, `R-GIT`, `D-EV` |
| Base move makes a conflict | none | none | no event exists | a `push` to the base branch names the moved base only | `D-EV`, `R-GIT` |
| Review decision | none | none | in no payload, note 8 | computed from the stored reviews and rules, or GraphQL `reviewDecision` | `G-PR`, `S-WH` |
| Merge state status | none | none | in no payload, note 8 | GraphQL `mergeStateStatus` or REST `mergeable_state` | `G-PR`, `S-WH` |

1. `D-EV` lists the actions `assigned`, `auto_merge_disabled`, `auto_merge_enabled`, `closed`, `converted_to_draft`, `demilestoned`, `dequeued`, `edited`, `enqueued`, `labeled`, `locked`, `milestoned`, `opened`, `ready_for_review`, `reopened`, `review_request_removed`, `review_requested`, `stacked`, `synchronize`, `unassigned`, `unlabeled` and `unlocked`.
2. `D-EV`, `closed`: "If merged is false in the webhook payload, the pull request was closed with unmerged commits."
   The same paragraph goes on: "If merged is true in the webhook payload, the pull request was merged."
3. `D-EV`, `edited`: "The title or body of a pull request was edited, or the base branch of a pull request was changed."
4. `D-EV`, `synchronize`: "A pull request's head branch was updated."
   The same paragraph goes on: "For example, the head branch was updated from the base branch or new commits were pushed to the head branch."
5. `S-EX` holds `mergeable` null and `mergeable_state` `unknown` in every example of `opened`, `reopened`, `synchronize`, `review_requested` and `review_request_removed`.
   `S-EX` holds `mergeable` true and `mergeable_state` `clean` in every example of `assigned`, `unassigned`, `labeled`, `unlabeled`, `locked`, `unlocked`, `closed`, `ready_for_review` and `converted_to_draft`.
   The schema types `mergeable` as boolean or null and `mergeable_state` as a string without an enumeration.
6. `R-PULL`: "If the value is null, then GitHub has started a background job to compute the mergeability."
   The same paragraph goes on: "After giving the job time to complete, resubmit the request."
7. `R-GIT`, "Checking mergeability of pull requests", names three steps: receive the pull request webhook, call the endpoint of the pull request to start the background job, and poll that endpoint until `mergeable` is true or false.
   The page says of the test merge commit: "Without this request, the merge Git refs will fall out of date until the next time someone views the pull request."
8. `G-PR` has `reviewDecision: PullRequestReviewDecision` and `mergeStateStatus: MergeStateStatus!` on `PullRequest`.
   Neither name, in camel case or snake case, occurs anywhere in `S-WH`.

## B. Reviews, review comments and review threads

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Review submitted | `pull_request_review` `submitted` | `review.id`, `.node_id`, `.state`, `.body`, `.commit_id`, `.submitted_at` | complete | `state` has no enumeration in the schema, V3 | `S-WH` `webhook-pull-request-review-submitted`, `P-EV` |
| Reviewer | `pull_request_review`, every action | `review.user.login`, `.id`, `.type`; `review.author_association` | complete, `user` may be null | nothing | `S-WH` `webhook-pull-request-review-submitted` |
| Review text changed | `pull_request_review` `edited`, note 1 | `changes.body.from`, `review.updated_at` | complete, previous text only | nothing | `S-WH` `webhook-pull-request-review-edited` |
| Review dismissed | `pull_request_review` `dismissed` | `review.state` is `dismissed` | complete | who dismissed is `sender`, the message is in no field | `S-WH`, `S-EX` |
| Review comment | `pull_request_review_comment` `created`, `edited`, `deleted` | `comment.id`, `.body`, `.path`, `.line`, `.side`, `.commit_id`, `.user` | complete | nothing | `S-WH` `webhook-pull-request-review-comment-created` |
| Diff hunk | `pull_request_review_comment`, every action | `comment.diff_hunk` | the hunk of the commented line only | the rest of the diff, section I | `S-WH` `webhook-pull-request-review-comment-created` |
| Comment to review | `pull_request_review_comment`, every action | `comment.pull_request_review_id`, `.in_reply_to_id` | complete, review ID may be null | nothing | `S-WH` `webhook-pull-request-review-comment-created` |
| Original position | `pull_request_review_comment`, every action | `comment.original_commit_id`, `.original_line`, `.position` | complete | nothing | `S-WH` `webhook-pull-request-review-comment-created` |
| Thread resolved | `pull_request_review_thread` `resolved`, `unresolved` | `action`, `thread.node_id`, `thread.comments[]` | no flag, the state is the action, cap 14 | the resolver is `sender`, optional in the schema | `S-WH` `webhook-pull-request-review-thread-resolved` |
| Thread time | `pull_request_review_thread`, every action | `updated_at` | optional, may be null | order threads by the comments' times | `S-WH` `webhook-pull-request-review-thread-resolved` |
| Reduced pull request | all three events | `pull_request` | reduced object, note 2, cap 13 | the missing fields come from the last `pull_request` delivery | `S-WH` |

1. `D-EV`, `pull_request_review` `edited`: "The body comment on a pull request review was edited."
2. The `pull_request` object of `webhook-pull-request-review-submitted`, `webhook-pull-request-review-comment-created` and `webhook-pull-request-review-thread-resolved` has no `merged`, `merged_by`, `mergeable`, `mergeable_state`, `rebaseable`, `comments`, `review_comments`, `commits`, `additions`, `deletions`, `changed_files` and `maintainer_can_modify`.
   It keeps `number`, `node_id`, `title`, `body`, `state`, `draft`, `user`, `head`, `base`, `labels`, `assignees`, `requested_reviewers`, `requested_teams`, `milestone`, `auto_merge`, `merge_commit_sha`, `merged_at`, `closed_at`, `created_at` and `updated_at`.
   In the review comment schema `draft` and `auto_merge` are optional.

## C. Comments on issues and pull requests

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Comment | `issue_comment` `created`, `edited`, `deleted` | `comment.id`, `.node_id`, `.body`, `.created_at`, `.updated_at` | complete | nothing | `S-WH` `webhook-issue-comment-created`, `P-EV` |
| Further actions | `issue_comment` `pinned`, `unpinned` | `comment.pin` | in the schema only | the docs page lists `created`, `deleted`, `edited` | `S-WH`, `D-EV` |
| Comment author | `issue_comment`, every action | `comment.user.login`, `.id`, `.type`; `comment.author_association` | complete, `user` may be null | nothing | `S-WH` `webhook-issue-comment-created` |
| Written through an App | `issue_comment`, every action | `comment.performed_via_github_app` | complete, null without an App | nothing | `S-WH` `webhook-issue-comment-created` |
| Previous text | `issue_comment` `edited` | `changes.body.from` | complete | nothing | `S-WH` `webhook-issue-comment-edited` |
| Issue or pull request | `issue_comment`, every action | `issue.number`, `issue.pull_request` | marker only: `url`, `merged_at`, link URLs | head, base and draft come from `pull_request` deliveries | `S-WH` `webhook-issue-comment-created` |
| Size of the text | `issue_comment`, every action | `comment.body` | no bound in docs or schema, note 1 | only the 25 MB cap of the delivery, V6 | `S-WH`, `D-EV` |

1. `S-WH` has `maxLength` only on five fields of alerts and advisories, none on a comment, review, pull request or check output field.

## D. Pushes, branches and tags

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Ref moved | `push`, no action | `ref`, `before`, `after` | complete | nothing | `S-WH` `webhook-push`, `P-EV` |
| Kind of move | `push` | `created`, `deleted`, `forced` | complete | nothing | `S-WH` `webhook-push` |
| Base ref | `push` | `base_ref` | may be null | nothing | `S-WH` `webhook-push` |
| Compare | `push` | `compare` | a URL only, note 1 | the compare result, section I | `S-WH` `webhook-push` |
| Commits | `push` | `commits[]`: `id`, `tree_id`, `message`, `timestamp`, `author`, `committer`, `distinct` | at most 2048, no flag, note 2, cap 1 | the Commits API | `D-EV`, `S-WH` `webhook-push` |
| Files of a commit | `push` | `commits[].added`, `.removed`, `.modified` | at most 3000 per commit, no flag, note 3, cap 2 | the Commits API | `S-WH` `webhook-push` |
| Author of a commit | `push` | `commits[].author.name`, `.email`, `.username`, `.date` | complete | nothing | `S-WH` `webhook-push` |
| Head commit | `push` | `head_commit` | same fields as `commits[]`, may be null | nothing | `S-WH` `webhook-push` |
| Parents | none in `push` | none | not in `commits[]` or `head_commit`, note 4 | `status` carries `commit.parents[]`, else the Commits API | `S-WH` |
| Verification | none in `push` | none | not in `commits[]` or `head_commit`, note 4 | `status` carries `commit.commit.verification`, else the Commits API | `S-WH` |
| Pusher | `push` | `pusher.name`, `pusher.email`, `sender` | complete | nothing | `S-WH` `webhook-push` |
| Time of the push | `push` | `repository.pushed_at` | complete | nothing | `S-WH` `webhook-push`, `S-EX` |
| Ref created | `create`, no action | `ref`, `ref_type`, `master_branch`, `description`, `pusher_type` | no commit SHA | the `push` with `created` true carries `after` | `S-WH` `webhook-create` |
| Ref deleted | `delete`, no action | `ref`, `ref_type`, `pusher_type` | no commit SHA | the `push` with `deleted` true carries `before` | `S-WH` `webhook-delete` |
| No push event, branches | `push` | none | none above 5000 branches at once, note 5, cap 3 | list the branches by request | `D-EV` |
| No push event, tags | `push` | none | none for more than three tags at once, note 5, cap 4 | list the tags by request | `D-EV`, `D-TRB` |
| No create or delete event | `create`, `delete` | none | none for more than three tags at once, note 6, caps 5 and 6 | list the tags by request | `D-EV` |

1. `S-WH` `webhook-push` `compare`: "URL that shows the changes in this ref update, from the before commit to the after commit."
   The description goes on that for a new ref based on the default branch it compares with the head of the default branch, and otherwise shows all commits until `after`.
2. `D-EV`, `push` `commits`: "The array includes a maximum of 2048 commits."
   The description goes on: "If necessary, you can use the Commits API to fetch additional commits."
3. `S-WH` `webhook-push` `commits[].added`: "A maximum of 3000 changed files will be reported per commit."
   The same sentence stands on `removed` and `modified`.
4. In `S-WH` the property `parents` exists in exactly one payload schema, `webhook-status` at `commit.parents`.
   The property `verification` exists in exactly one payload schema, `webhook-status` at `commit.commit.verification`.
5. `D-EV`, `push`: "Events will not be created if more than 5000 branches are pushed at once."
   The same paragraph goes on: "Events will not be created for tags when more than three tags are pushed at once."
6. `D-EV`, `create`: "This event will not occur when more than three tags are created at once."
   `D-EV`, `delete`: "This event will not occur when more than three tags are deleted at once."

## E. Check suites, check runs and commit statuses

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Check suite | `check_suite` `completed`, `requested`, `rerequested` | `check_suite.id`, `.node_id`, `.head_sha`, `.head_branch`, `.status`, `.conclusion` | complete | nothing | `S-WH` `webhook-check-suite-completed`, `P-EV` |
| Suite times and move | `check_suite`, every action | `check_suite.created_at`, `.updated_at`, `.before`, `.after` | complete | nothing | `S-WH` `webhook-check-suite-completed` |
| Suite app | `check_suite`, every action | `check_suite.app.id`, `.slug`, `.name` | complete | nothing | `S-WH` `webhook-check-suite-completed` |
| Suite run count | `check_suite`, every action | `check_suite.latest_check_runs_count` | a count only | the runs arrive as `check_run` events | `S-WH` `webhook-check-suite-completed` |
| Check run | `check_run` `created`, `completed` | `check_run.id`, `.name`, `.head_sha`, `.status`, `.conclusion`, `.external_id` | complete | nothing | `S-WH` `webhook-check-run-completed`, `P-EV` |
| Run times | `check_run`, every action | `check_run.started_at`, `.completed_at` | complete | nothing | `S-WH` `webhook-check-run-completed` |
| Run app and suite | `check_run`, every action | `check_run.app`, `check_run.check_suite.id`, `.head_branch`, `.head_sha` | complete | nothing | `S-WH` `webhook-check-run-completed` |
| Run output | `check_run`, every action | `check_run.output.title`, `.summary`, `.text` | each may be null, no bound in the schema, note 1 | V6 | `S-WH`, `R-CHECK` |
| Annotations | `check_run`, every action | `check_run.output.annotations_count`, `.annotations_url` | a count and a URL only, cap 11 | the annotations, section I | `S-WH` `check-run-with-simple-check-suite` |
| Pull requests of a check | `check_suite`, `check_run` | `pull_requests[]`: `number`, `id`, `head.sha`, `head.ref`, `base.sha`, `base.ref` | empty for a fork push, note 2, cap 8 | join `head_sha` to `pull_request.head.sha` | `D-EV`, `S-WH` |
| Head branch of a check | `check_suite`, `check_run` | `check_suite.head_branch` | null for a fork push, note 2, cap 8 | join `head_sha` to `pull_request.head.sha` | `D-EV` |
| Actions of an organization hook | `check_suite` | `action` | `completed` only, note 3, cap 9 | `requested` and `rerequested` reach an App only | `D-EV` |
| Actions of an organization hook | `check_run` | `action` | `created` and `completed` only, note 4, cap 10 | the other two reach one App only, note 5 | `D-EV` |
| Actions of an App hook | `check_suite` `requested`, `rerequested` | `action` | need write access to Checks, note 6 | nothing | `D-EV`, `P-EV` |
| Actions of an App hook | `check_run` `rerequested`, `requested_action` | `action`, `requested_action.identifier` | need write access to Checks, only the addressed App, note 5 | whether an App gets runs of other Apps, V1 | `D-EV` |
| Commit status | `status`, no action | `sha`, `context`, `state`, `description`, `target_url`, `id`, `name` | complete | nothing | `S-WH` `webhook-status`, `P-EV` |
| Status times | `status` | `created_at`, `updated_at` | complete | nothing | `S-WH` `webhook-status` |
| Branches of a status | `status` | `branches[]`: `name`, `commit.sha`, `protected` | at most 10, no flag, note 7, cap 12 | list the branches of the commit by request | `D-EV`, `S-WH` `webhook-status` |
| Commit of a status | `status` | `commit.sha`, `commit.parents[]`, `commit.commit.message`, `commit.commit.tree` | complete | nothing | `S-WH` `webhook-status` |
| Verification of that commit | `status` | `commit.commit.verification.verified`, `.reason`, `.signature`, `.payload`, `.verified_at` | complete, only in `status` | a commit without a status has no verification in any delivery | `S-WH` `webhook-status` |

1. `R-CHECK` states for the request that writes a check run that `summary` and `text` have a maximum length of 65535 characters.
   `S-WH` gives no length for the same fields of the payload.
2. `D-EV`, `check_run` and `check_suite`: "Pushes to a branch in a forked repository are not detected and return an empty pull_requests array and a null value for head_branch."
3. `D-EV`, `check_suite`: "Repository and organization webhooks only receive payloads for the completed event types in repositories."
4. `D-EV`, `check_run`: "Repository and organization webhooks only receive payloads for the created and completed event types in repositories."
5. `D-EV`, `check_run` `rerequested`: "Only the GitHub App that someone requests to re-run the check will receive the rerequested payload."
   `D-EV`, `check_run` `requested_action`: "Only the GitHub App someone requests to perform an action will receive the requested_action payload."
6. `D-EV`, `check_suite`: "To receive the requested and rerequested event types, the app must have at least write-level access for the \"Checks\" permission."
   `D-EV`, `check_run`: "To receive the rerequested and requested_action event types, the app must have at least write-level access for the \"Checks\" permission."
   `P-EV` counts 8 148 deliveries of `check_suite` `requested` in seven days, an action the docs give to no organization webhook.
7. `D-EV`, `status` `branches`: "The array includes a maximum of 10 branches."

## F. Workflow runs and workflow jobs

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Workflow run | `workflow_run` `requested`, `in_progress`, `completed` | `workflow_run.id`, `.name`, `.status`, `.conclusion`, `.head_sha`, `.head_branch` | complete | nothing | `S-WH` `webhook-workflow-run-completed`, `P-EV` |
| Attempt and number | `workflow_run`, every action | `workflow_run.run_attempt`, `.run_number`, `.previous_attempt_url` | complete | whether a re-run sends new events, V4 | `S-WH` `webhook-workflow-run-completed` |
| Workflow file and trigger | `workflow_run`, every action | `workflow_run.path`, `.event`, `.workflow_id`, `workflow.path`, `workflow.state` | complete | the content of the workflow file, section I | `S-WH` `webhook-workflow-run-completed` |
| Run times | `workflow_run`, every action | `workflow_run.created_at`, `.updated_at`, `.run_started_at` | complete | nothing | `S-WH` `webhook-workflow-run-completed` |
| Run actors | `workflow_run`, every action | `workflow_run.actor`, `.triggering_actor` | each may be null | nothing | `S-WH` `webhook-workflow-run-completed` |
| Run head | `workflow_run`, every action | `workflow_run.head_repository.full_name`, `.head_commit`, `.check_suite_id` | complete | nothing | `S-WH` `webhook-workflow-run-completed` |
| Pull requests of a run | `workflow_run`, every action | `workflow_run.pull_requests[]`: `number`, `id`, `head`, `base` | the docs state no rule for forks | V5; join `head_sha` to `pull_request.head.sha` | `S-WH`, `S-EX` |
| Workflow job | `workflow_job` `queued`, `waiting`, `in_progress`, `completed` | `workflow_job.id`, `.run_id`, `.run_attempt`, `.name`, `.status`, `.conclusion`, `.head_sha` | complete | no `pull_requests` field at all, cap 27 | `S-WH` `webhook-workflow-job-completed` |
| Job times and runner | `workflow_job`, every action | `workflow_job.created_at`, `.started_at`, `.completed_at`, `.runner_name`, `.labels` | complete | nothing | `S-WH` `webhook-workflow-job-completed` |
| Job steps | `workflow_job`, every action | `workflow_job.steps[]`: `name`, `number`, `status`, `conclusion`, `started_at`, `completed_at` | complete, no log lines | the logs, section I | `S-WH` `webhook-workflow-job-in-progress` |
| Logs | none | `workflow_run.logs_url`, `workflow_job.check_run_url` | URLs only | job logs come by request only, section I | `S-WH` |
| Workflow dispatch | `workflow_dispatch`, no action, App only | `ref`, `workflow`, `inputs` | complete, never to an organization hook, cap 17 | the `workflow_run` `requested` that follows | `D-EV`, `S-WH` `webhook-workflow-dispatch` |

`D-EV` lists `workflow_run` and `workflow_job` for repository, organization, enterprise and App webhooks, and an App needs read access to Actions.
`P-EV` counts `workflow_run` `requested`, `in_progress` and `completed` in production and no `workflow_job` delivery, because the hub did not accept that event before ADR-1937.

## G. Repository, access, installation and the other events

"Both" means that an organization webhook and an App webhook get the event.

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Repository created or changed | `repository` `created`, `edited`, `privatized`, `publicized`, `unarchived` | `repository` | both; complete | nothing | `D-EV`, `S-WH` `webhook-repository-edited` |
| Default branch changed | `repository` `edited` | `changes.default_branch.from`, `repository.default_branch` | both; also `description`, `homepage`, `topics` | no other setting is named in `changes` | `S-WH` `webhook-repository-edited` |
| Repository renamed | `repository` `renamed` | `changes.repository.name.from` | both; complete | nothing | `S-WH` `webhook-repository-renamed` |
| Repository transferred | `repository` `transferred` | `changes.owner.from` | both; only to the new owner's account, note 1, cap 25 | the old owner learns it from no delivery | `D-EV`, `S-WH` |
| Repository archived | `repository` `archived` | `repository.archived` | both; complete | nothing | `S-WH` `webhook-repository-archived` |
| Repository deleted | `repository` `deleted` | `repository` | organization hook only, note 2, cap 24 | an App learns it from `installation_repositories` or a request | `S-WH` `webhook-repository-deleted` |
| Branch protection rule | `branch_protection_rule` `created`, `edited`, `deleted` | `rule`, `changes` | both; the rule's definition | the rule evaluated for a pull request, section I | `S-WH` `webhook-branch-protection-rule-edited` |
| Branch protection switch | `branch_protection_configuration` `enabled`, `disabled` | `repository` only | both; no rule in the payload | the rules come from `branch_protection_rule` | `S-WH` `webhook-branch-protection-configuration-disabled` |
| Ruleset | `repository_ruleset` `created`, `edited`, `deleted` | `repository_ruleset.rules`, `.conditions`, `.enforcement`, `.bypass_actors`, `changes` | both; definitions only | the rules evaluated for a branch, section I | `S-WH` `webhook-repository-ruleset-edited` |
| Label definition | `label` `created`, `edited`, `deleted`, `archived`, `unarchived` | `label`, `changes` | both; complete | a label on a pull request arrives as `pull_request` `labeled` | `D-EV`, `S-WH` `webhook-label-edited` |
| Collaborator | `member` `added`, `edited`, `removed` | `member`, `changes.permission`, `changes.role_name` | both; direct grants only, note 3 | access through a team or the organization role, section I | `D-EV`, `S-WH` `webhook-member-added` |
| Team membership | `membership` `added`, `removed` | `member`, `team`, `scope` | both; `scope` is always `team` | nothing | `D-EV`, `S-WH` `webhook-membership-added` |
| Team | `team` `created`, `edited`, `deleted`, `added_to_repository`, `removed_from_repository` | `team`, `repository`, `changes.repository.permissions.from` | both; never a repository webhook | nothing | `D-EV`, `S-WH` `webhook-team-edited` |
| Team added to a repository | `team_add`, no action | `team`, `repository` | both; complete | nothing | `S-WH` `webhook-team-add` |
| Organization and members | `organization` `member_added`, `member_removed`, `member_invited`, `renamed`, `deleted` | `membership.role`, `membership.user`, `changes` | both; complete | nothing | `S-WH` `webhook-organization-member-added` |
| Installation | `installation` `created`, `deleted`, `suspend`, `unsuspend`, `new_permissions_accepted` | `installation.id`, `.permissions`, `.events`, `.repository_selection`, `repositories[]` | App only, without a subscription, note 4 | no token in the payload, section I | `D-EV`, `S-WH` `webhook-installation-created` |
| Installation repositories | `installation_repositories` `added`, `removed` | `repositories_added[]`, `repositories_removed[]`, `repository_selection` | App only; empty array case, note 5, cap 19 | list the installation's repositories by request | `D-EV`, `S-WH` |
| Installation target | `installation_target` `renamed` | `account`, `changes`, `target_type` | App only; complete | nothing | `S-WH` `webhook-installation-target-renamed` |
| Hook deleted | `meta` `deleted` | `hook_id`, `hook` | both; complete | nothing | `D-EV`, `S-WH` `webhook-meta-deleted` |
| Hook created | `ping`, no action | `hook_id`, `hook.active`, `hook.events`, `hook.config`, `zen` | both; sent when a webhook is created | a later change of the hook is in no delivery | `D-EV`, `S-WH` `webhook-ping` |
| Repository made public | `public`, no action | `repository` | both; complete | nothing | `D-EV`, `S-WH` `webhook-public` |
| Release | `release` with 7 actions | `release.tag_name`, `.target_commitish`, `.draft`, `.prerelease`, `.assets[]`, `.body` | both; complete | the asset contents | `S-WH` `webhook-release-published` |
| Deployment | `deployment` `created` | `deployment.id`, `.sha`, `.ref`, `.environment`, `.payload`, `workflow_run` | both; complete | nothing | `S-WH` `webhook-deployment-created` |
| Deployment status | `deployment_status` `created` | `deployment_status.state`, `.environment`, `deployment`, `check_run`, `workflow_run` | both; none for `inactive`, note 6, cap 18 | read the statuses by request | `D-EV`, `S-WH` |
| Merge group | `merge_group` `checks_requested`, `destroyed` | `merge_group.head_sha`, `.head_ref`, `.base_sha`, `.base_ref`, `.head_commit`, `reason` | App only; complete | the pull requests of the group are not listed | `D-EV`, `S-WH` `webhook-merge-group-checks-requested` |
| Issue | `issues` with 21 documented actions | `issue`, `changes`, `label`, `assignee` | both; complete | `status_changed` is in the docs and not in the schema, note 7 | `D-EV`, `S-WH`, `P-EV` |
| Sub-issue | `sub_issues` with 4 actions | `parent_issue`, `sub_issue`, `parent_issue_id`, `sub_issue_id`, `sub_issue_repo` | both; complete | nothing | `D-EV`, `S-WH` `webhook-sub-issues-sub-issue-added` |
| Related issue | `issue_relates_to` `relates_to_added`, `relates_to_removed` | `issue`, `related_issue`, `related_issue_id` | both; across repositories the related issue is left out, note 8, cap 20 | read the relation by request | `D-EV` |

1. `D-EV`, `repository` `transferred`: "This event is only sent to the account where the ownership is transferred."
2. `S-WH`, description of the webhook `repository-deleted`: "GitHub Apps and repository webhooks will not receive this event."
3. `D-EV`, `member`: "This event occurs when there is activity relating to collaborators in a repository."
   The actions are described as an accepted invitation to a repository, a changed permission of a collaborator and a removed collaborator.
   Access a team brings arrives as `team` `added_to_repository` or `team_add`, and no source says that `member` fires for it.
4. `D-EV`, `installation` and `installation_repositories`: "All GitHub Apps receive this event by default."
   The same paragraph goes on: "You cannot manually subscribe to this event."
5. `D-EV`, `installation_repositories` `repositories_removed`: "When repository_selection changes from all to selected, this array is empty."
6. `D-EV`, `deployment_status`: "A webhook event is not fired for deployment statuses with an inactive state."
7. `D-EV` lists `status_changed`, `field_added` and `field_removed` for `issues`.
   `S-WH` 12.2.1 has `issues-field-added` and `issues-field-removed` and no `issues-status-changed`.
   `P-EV` counts 127 deliveries of `issues` `status_changed`.
8. `D-EV`, `issue_relates_to`: "Each cross-repository delivery contains only the issue in the repository receiving the delivery and omits the related issue, its ID, and its repository details."

### The count of events

The docs page `D-EV` has 78 event sections, and the availability list of each was counted again on 2026-12-22.

| Group | Count in `D-EV` | Count in `S-WH` 12.2.1 |
|---|---|---|
| Documented events | 78 | 76 |
| For an organization webhook | 66 | 64 |
| For an App webhook | 70 | 68 |
| For either of the two | 76 | 74 |
| For a repository webhook | 57 | 55 |

- The count confirms ADR-1937 section 3: 78 documented, 66 for an organization webhook, 70 for an App, 76 together.
- App only, 10 events: `deployment_protection_rule`, `deployment_review`, `github_app_authorization`, `installation`, `installation_repositories`, `installation_target`, `merge_group`, `repository_dispatch`, `security_advisory` and `workflow_dispatch`.
- Organization or repository webhook only, 6 events: `package`, `projects_v2`, `projects_v2_item`, `projects_v2_status_update`, `repository_import` and `repository_vulnerability_alert`.
- For neither: `marketplace_purchase` (a GitHub Marketplace listing) and `sponsorship` (a sponsored account).
- Difference between docs and schema: `code_scanning_analysis` and `secret_scanning_custom_pattern` are documented, both for an organization and an App webhook, and are not in `S-WH` 12.2.1.
- The docs call `code_scanning_analysis` a public preview that may change.
- For the 76 events both sources have, the availability lists of `D-EV` and the `supported-webhook-types` of `S-WH` are the same.
- `S-WH` names four events with dashes in its `subcategory`: `custom-property-values`, `issue-dependencies`, `issue-relates-to` and `sub-issues` stand for the documented `custom_property_values`, `issue_dependencies`, `issue_relates_to` and `sub_issues`.

## H. Delivery behaviour

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Order of deliveries | every delivery | the timestamps of the payload | no ordering guarantee, note 1 | order by the payload's times, not by arrival | `D-TRB` |
| Sequence number | every delivery | none | none documented, note 2 | the hub's own `seq` orders the arrival only | `D-EV`, `S-WH` |
| Delay | every delivery | none | a few minutes are possible, note 3 | nothing | `D-TRB` |
| Throttling | every delivery | `throttled_at` of the delivery list | GitHub may slow deliveries down, note 4 | read `throttled_at` from the delivery list | `D-TRB`, `S-API` `hook-delivery-item` |
| Hook of a delivery | header | `X-GitHub-Hook-ID` | complete, note 5 | nothing | `D-EV` |
| Event of a delivery | header | `X-GitHub-Event` | complete, note 5 | the action is `action` of the payload | `D-EV`, `D-BP` |
| Delivery ID | header | `X-GitHub-Delivery` | complete, note 5 | whether two hooks share it, V2 | `D-EV` |
| Signature | header | `X-Hub-Signature-256` | absent without a secret, note 6 | nothing | `D-EV`, `D-TRB` |
| Kind and owner of the hook | header | `X-GitHub-Hook-Installation-Target-Type`, `-ID` | complete, note 5 | the documented example value is `repository` | `D-EV` |
| Redelivery keeps its ID | header | `X-GitHub-Delivery` | same as the original, note 7 | the replay guard must let a wanted redelivery pass | `D-BP` |
| Answer time | every delivery | none | a `2XX` within 10 seconds, note 8 | nothing | `D-BP`, `D-TRB` |
| Automatic redelivery | none | none | never, note 9, cap 21 | list the deliveries and redeliver by request | `D-FAIL` |
| Redelivery window | none | none | the past 3 days, note 10, cap 21 | an older delivery is read from the API as a fact, not as a delivery | `D-RED`, `D-VIEW` |
| Payload cap | every delivery | none | 25 MB, a larger one is not delivered, note 11, cap 7 | read the fact by request | `D-EV` |
| List deliveries, organization hook | `GET /orgs/{org}/hooks/{hook_id}/deliveries` | fields of note 12 | cursor paging, `per_page` up to 100, note 13 | organization permission "Webhooks" read, note 14 | `S-API`, `R-ORG`, `R-PERM` |
| List deliveries, App hook | `GET /app/hook/deliveries` | fields of note 12 | cursor paging, `per_page` up to 100, note 13 | needs the App's JWT, note 15 | `S-API`, `R-APP` |
| One delivery with its body | `GET` of the list route plus `/{delivery_id}` | adds `url`, `request`, `response` | within the 3 days | nothing | `S-API` `hook-delivery` |
| Redeliver, organization hook | `POST /orgs/{org}/hooks/{hook_id}/deliveries/{delivery_id}/attempts` | answers `202` | organization permission "Webhooks" write, note 14 | nothing | `S-API`, `R-PERM` |
| Redeliver, App hook | `POST /app/hook/deliveries/{delivery_id}/attempts` | answers `202` | needs the App's JWT, note 15 | nothing | `S-API`, `R-APP` |
| Rate cost of these endpoints | none | none | not documented per endpoint, note 16 | V9 | `R-RATE` |
| Active flag, organization hook | `GET /orgs/{org}/hooks/{hook_id}` | `active` | complete; no `last_response`, cap 23 | the result of the last delivery comes from the delivery list | `S-API` `org-hook` |
| Active flag, App hook | `GET /app/hook/config` | `url`, `content_type`, `secret`, `insecure_ssl` | no `active` in any REST schema, note 17 | V10 | `S-API` `webhook-config`, `D-TYP` |
| Automatic disabling | none | none | documented for one case only, note 18 | V8 | `D-TRB` |
| Wrong secret | none | none | GitHub does not see it, note 19 | the hub must count refused signatures itself | `D-TRB`, `S-API` |
| Sender | every delivery | `sender` | may be the ghost user, note 20, cap 22 | nothing | `D-EV` |

1. `D-TRB`: "GitHub may deliver webhooks in a different order than the order in which the events took place."
   The same paragraph goes on: "If you need to know when the event occurred relative to another event, you should use the timestamps that are included in the delivery payload."
2. Neither the list of delivery headers in `D-EV` nor the common payload properties name a sequence number.
3. `D-TRB`: "Webhook deliveries can take a few minutes to be delivered and to appear in the recent deliveries log."
4. `D-TRB`: "If your account experiences a surge in webhook deliveries, GitHub may temporarily throttle the rate of deliveries to your account."
5. `D-EV`, "Delivery headers": "X-GitHub-Hook-ID: The unique identifier of the webhook."
   "X-GitHub-Event: The name of the event that triggered the delivery."
   "X-GitHub-Delivery: A globally unique identifier (GUID) to identify the event."
   "X-GitHub-Hook-Installation-Target-Type: The type of resource where the webhook was created."
   "X-GitHub-Hook-Installation-Target-ID: The unique identifier of the resource where the webhook was created."
   The list also names `X-Hub-Signature`, the SHA-1 digest kept for compatibility, and a `User-Agent` with the prefix `GitHub-Hookshot/`.
6. `D-TRB`: "The X-Hub-Signature-256 header will not be present if you have not configured a secret for your webhook."
7. `D-BP`: "If you request a redelivery, the X-GitHub-Delivery header will be the same as in the original delivery."
8. `D-BP`: "Your server should respond with a 2XX response within 10 seconds of receiving a webhook delivery."
   The same paragraph goes on: "If your server takes longer than that to respond, then GitHub terminates the connection and considers the delivery a failure."
9. `D-FAIL`: "GitHub does not automatically redeliver failed deliveries."
10. `D-RED`: "You can redeliver webhook deliveries that occurred in the past 3 days."
    `D-VIEW`: "You can view details about webhook deliveries that occurred in the past 3 days."
11. `D-EV`, "Payload cap": "Payloads are capped at 25 MB."
    The same paragraph goes on: "If an event generates a larger payload, GitHub will not deliver a payload for that webhook event."
12. `S-API` `hook-delivery-item` has `id`, `guid`, `delivered_at`, `redelivery`, `duration`, `status`, `status_code`, `event`, `action`, `installation_id`, `repository_id` and `throttled_at`.
    All but `throttled_at` are required, and `action`, `installation_id`, `repository_id` and `throttled_at` may be null.
    `D-FAIL` says of the list: "The data for a failed delivery will have a status value that is not OK."
13. Both list routes take `per_page` (default 30, "max 100"), `cursor` and `status` (`success` or `failure`).
    `R-ORG` and `R-APP` say of `cursor`: "Refer to the link header for the next and previous page cursors."
14. `R-PERM`, "Organization permissions for Webhooks", lists the two `GET` routes of deliveries and `GET /orgs/{org}/hooks/{hook_id}` with read, and the redelivery route with write, for user and installation tokens.
    `R-ORG` says of a classic token: "OAuth app tokens and personal access tokens (classic) need admin:org_hook scope."
    `R-ORG` also says: "You must be an organization owner to use this endpoint."
15. `R-APP`, on each App hook route: "You must use a JWT to access this endpoint."
    `S-API` marks the App hook routes `enabledForGitHubApps` false, so an installation token does not open them.
16. `R-RATE` counts every request against the primary limit and gives points for the secondary limit: 1 for most `GET` requests and 5 for most `POST` requests.
    `R-RATE` adds: "Some REST API endpoints have a different point cost that is not shared publicly."
    No page states the cost of the delivery routes or which primary limit a request signed with the App's JWT counts against.
17. `D-TYP`: "A GitHub App webhook cannot be deleted, but you can deactivate it to stop receiving webhook deliveries."
    Neither `webhook-config` nor `integration` (the answer of `GET /app`) of `S-API` has a field for that switch.
18. `D-TRB` names one case: a webhook created by an OAuth app "will be automatically disabled" when the organization has restricted that app's access.
    No page read says that GitHub disables a webhook after failed deliveries.
19. GitHub signs with the secret it holds and learns the receiver's verdict only from the HTTP status.
    `D-TRB`: "The invalid HTTP response error occurs when your server returns a 4xx or 5xx status in response to a webhook delivery from GitHub."
    A delivery the hub refuses for its signature therefore shows in the delivery list with that `status_code` and a `status` that is not `OK`.
20. `D-EV`, "The sender property": "In these cases, sender is populated with the ghost user, a placeholder account whose login is ghost and whose id isn't tied to a real, current user."

## I. Facts computed on demand and in no delivery

| Fact | Event and action | Payload field | Complete or capped | What is missing and what covers it | Source |
|---|---|---|---|---|---|
| Merge state | none | `mergeable`, `mergeable_state` exist, not computed | in no delivery as a result, cap 16 | REST pull request or GraphQL `mergeStateStatus`, by request | `R-PULL`, `R-GIT`, `G-PR` |
| Compare result | none | `push.compare` is a URL | in no delivery | the compare endpoint, or git on a local clone | `S-WH` `webhook-push` |
| File list of a pull request | none | `pull_request.changed_files` is a count | in no delivery | the files endpoint, or `push` `commits[]` within caps 1 and 2 | `S-WH` |
| Diff and file contents | none | `comment.diff_hunk` is one hunk | in no delivery | the contents and diff endpoints, or git on a local clone | `S-WH` |
| Commit parents | `status` only | `commit.parents[]` | in no `push` or `pull_request` delivery | the Commits API, or git on a local clone | `S-WH` `webhook-status` |
| Commit verification | `status` only | `commit.commit.verification` | in no `push` or `pull_request` delivery | the Commits API, note 1 | `S-WH` `webhook-status`, `R-COMMIT` |
| Evaluated rules | none | definitions in `branch_protection_rule`, `repository_ruleset` | in no delivery | the rules endpoints for a branch, by request | `S-WH` |
| Review decision | none | none | in no delivery | computed from stored reviews, or GraphQL `reviewDecision` | `G-PR` |
| Rate limit state | none | none | in no delivery | the response headers of a request and `GET /rate_limit` | `R-RATE` |
| Job logs | none | `workflow_run.logs_url` is a URL | in no delivery | the logs endpoints | `S-WH` |
| Artifacts | none | `workflow_run.artifacts_url` is a URL | in no delivery | the artifacts endpoints | `S-WH` |
| Annotations | none | `check_run.output.annotations_count` is a count | in no delivery, cap 11 | the annotations endpoint | `S-WH` |
| Effective permission of a collaborator | none | `member` `changes.permission` for direct grants | in no delivery | the collaborator permission endpoint | `D-EV`, `S-WH` |
| Installation token | none | `installation.id` only | in no delivery | created by request with the App's JWT | `S-WH` `webhook-installation-created` |

1. `R-COMMIT`: "The response will include a verification object that describes the result of verifying the commit's signature."

## Caps and omissions

1. A `push` lists at most 2048 commits in `commits[]` and carries no flag that says the list was cut (`D-EV`, `S-WH` `webhook-push`).
2. A commit of a `push` lists at most 3000 changed files in `added`, `removed` and `modified` and carries no flag (`S-WH` `webhook-push`).
3. No `push` event is created when more than 5000 branches are pushed at once (`D-EV`).
4. No `push` event is created for tags when more than three tags are pushed at once (`D-EV`, `D-TRB`).
5. No `create` event occurs when more than three tags are created at once (`D-EV`).
6. No `delete` event occurs when more than three tags are deleted at once (`D-EV`).
7. No delivery is sent for an event whose payload would be larger than 25 MB (`D-EV`).
8. The check events of a push to a branch in a fork have an empty `pull_requests` array and a null `head_branch` (`D-EV`).
9. An organization webhook gets only the action `completed` of `check_suite` (`D-EV`).
10. An organization webhook gets only the actions `created` and `completed` of `check_run` (`D-EV`).
11. `check_run.output` has only `annotations_count` and `annotations_url` of the annotations (`S-WH` `check-run-with-simple-check-suite`).
12. `status.branches` lists at most 10 branches (`D-EV`, `S-WH` `webhook-status`).
13. The `pull_request` object inside review, review comment and review thread events is reduced as note 2 of section B lists (`S-WH`).
14. A review thread payload has only `node_id` and `comments` in `thread`, and its state is the action (`S-WH` `webhook-pull-request-review-thread-resolved`).
15. `pull_request` `synchronize` has `before` and `after` and no `forced` field (`S-WH` `webhook-pull-request-synchronize`).
16. Corrected: `mergeable` is null and `mergeable_state` `unknown` in the examples of the actions that follow a change of head, base or state (`opened`, `reopened`, `synchronize`, review requests), while other actions carry a value computed earlier that no later delivery refreshes (`S-EX`, `R-PULL`).
17. The ten App-only events never reach an organization webhook (`D-EV`).
18. No `deployment_status` event is sent for a status with the state `inactive` (`D-EV`).
19. `repositories_removed` is empty when the repository selection changes from all to selected (`D-EV`).
20. An `issue_relates_to` delivery across repositories omits the related issue, its ID and its repository (`D-EV`).
21. A delivery can be redelivered only for the past 3 days and never automatically (`D-RED`, `D-FAIL`).
22. `sender` can be the ghost user (`D-EV`).
23. The organization hook object of the REST API has no `last_response`, unlike the repository hook object and the `hook` of a `ping` payload (`S-API` `org-hook`, `S-WH` `webhook-ping`).
24. `repository` `deleted` reaches an organization webhook and never an App webhook or a repository webhook (`S-WH` `repository-deleted`).
25. `repository` `transferred` is sent only to the account that receives the repository (`D-EV`).
26. `check_run` `rerequested` and `requested_action` reach only the one App that is addressed, and `check_suite` `requested` and `rerequested` only an App with write access to Checks (`D-EV`).
27. A `workflow_job` payload has no `pull_requests` field and no workflow path, only `run_id`, `head_sha`, `head_branch` and `workflow_name` (`S-WH` `webhook-workflow-job-completed`).
28. `create` and `delete` carry the ref name and no commit SHA (`S-WH` `webhook-create`, `webhook-delete`).
29. `issue_comment` carries of a pull request only the marker `issue.pull_request` with URLs and `merged_at`, no head and no base (`S-WH` `webhook-issue-comment-created`).
30. A delivery can arrive minutes late and out of order, and no payload or header carries a sequence number (`D-TRB`, `D-EV`).
31. The delivery log, the only source of a missed delivery, reaches back 3 days (`D-VIEW`).
32. `X-Hub-Signature-256` is absent when the webhook has no secret (`D-TRB`).
33. `code_scanning_analysis`, `secret_scanning_custom_pattern` and the action `issues` `status_changed` are documented and missing in `S-WH` 12.2.1, so a schema check must not refuse an unknown event or action (`D-EV`, `S-WH`, `P-EV`).
34. `installation` and `installation_repositories` cannot be subscribed to and reach only an App webhook (`D-EV`).
35. `branch_protection_configuration` carries no rule, only the repository (`S-WH` `webhook-branch-protection-configuration-disabled`).
36. `merge_group` names the head and base of the group and not the pull requests in it (`S-WH` `webhook-merge-group-checks-requested`).

## Could not verify

Each query reads `hub.github_delivery_raw` only, returns counts or shapes and never a body.
`headers` holds lower-case header names (migration `20261221213000_github_delivery_raw`).
A query that parses `body` assumes a JSON body, which GitHub sends for the content type `application/json`.

V1: Whether an App webhook gets `check_run` `created` and `completed` of other Apps such as GitHub Actions.
`P-EV` proves that production received `check_run` `created` (75 757) and `completed` (75 787) in seven days.
`P-EV` does not say which hook brought them or whose App made the runs, because `hub.github_delivery` stores neither.
The docs state the limit only for repository and organization webhooks and say nothing about the runs of other Apps.

```sql
SELECT headers->>'x-github-hook-installation-target-type' AS hook_kind,
       action,
       convert_from(body, 'UTF8')::jsonb #>> '{check_run,app,slug}' AS run_app,
       count(*) AS deliveries
FROM hub.github_delivery_raw
WHERE event = 'check_run'
GROUP BY 1, 2, 3
ORDER BY 1, 2, 4 DESC;
```

V2: Whether two hooks send two delivery IDs for one event.
ADR-1937 section 4.1 expects two delivery IDs.
`S-API` `hook-delivery-item` describes `guid` as "Unique identifier for the event (shared with all deliveries for all webhooks that subscribe to this event)", which points the other way.
No page says in words that `X-GitHub-Delivery` equals that `guid`.
`P-EV` does not settle it: `hub.github_delivery` and the raw table both hold a delivery ID once, so a shared ID shows only as a missing second copy.
If the IDs are shared, the replay guard stores one copy, and an event both kinds bring shows under one hook kind only.

```sql
SELECT event,
       count(*) FILTER (WHERE headers->>'x-github-hook-installation-target-type' = 'organization') AS from_organization_hook,
       count(*) FILTER (WHERE headers->>'x-github-hook-installation-target-type' = 'integration') AS from_app_hook,
       count(*) FILTER (WHERE headers->>'x-github-hook-installation-target-type' NOT IN ('organization', 'integration')) AS other_kind,
       count(DISTINCT hook_id) AS hooks
FROM hub.github_delivery_raw
GROUP BY event
ORDER BY event;
```

The value `integration` for an App hook is itself not documented; the column `other_kind` shows when it differs.

V3: Whether a pending review is ever delivered.
`P-EV` counts 116 `pull_request_review` `submitted` and no other action, and stores no review state.
The schema gives `review.state` no enumeration, and the docs name no event for a review that is started and not submitted.

```sql
SELECT action,
       lower(convert_from(body, 'UTF8')::jsonb #>> '{review,state}') AS review_state,
       (convert_from(body, 'UTF8')::jsonb #>> '{review,submitted_at}') IS NULL AS without_submit_time,
       count(*) AS deliveries
FROM hub.github_delivery_raw
WHERE event = 'pull_request_review'
GROUP BY 1, 2, 3
ORDER BY 1, 2;
```

V4: Whether a re-run emits new `workflow_run` and `workflow_job` events.
`P-EV` proves that `workflow_run` `requested`, `in_progress` and `completed` arrive, and stores no `run_attempt`, so it does not show a second attempt.
The schema has `run_attempt` and `previous_attempt_url`, and no page says which actions a re-run sends.

```sql
SELECT event,
       action,
       (convert_from(body, 'UTF8')::jsonb #>> ARRAY[event, 'run_attempt'])::int > 1 AS later_attempt,
       count(*) AS deliveries
FROM hub.github_delivery_raw
WHERE event IN ('workflow_run', 'workflow_job')
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3;
```

V5: Whether `workflow_run.pull_requests` is filled for a run of a fork's branch.
`P-EV` does not settle it: it proves the three actions arrive and stores no payload field.
The docs state the empty array for forks only for `check_run` and `check_suite`.

```sql
SELECT (j #>> '{workflow_run,head_repository,full_name}') IS DISTINCT FROM (j #>> '{repository,full_name}') AS from_fork,
       j #>> '{workflow_run,event}' AS trigger,
       jsonb_array_length(j #> '{workflow_run,pull_requests}') AS pull_requests,
       count(*) AS deliveries
FROM (SELECT convert_from(body, 'UTF8')::jsonb AS j FROM hub.github_delivery_raw WHERE event = 'workflow_run') AS d
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3;
```

V6: The size limits of comment texts, pull request texts and check output texts in payloads.
`P-EV` does not settle it: before ADR-1937 the hub read at most 1 MiB and recorded no size.
The schema has no `maxLength` on these fields, and the only documented bound of a delivery is 25 MB.

```sql
SELECT event,
       count(*) AS deliveries,
       max(size) AS largest_delivery,
       max(length(coalesce(j #>> '{comment,body}', j #>> '{review,body}', j #>> '{pull_request,body}', j #>> '{issue,body}'))) AS longest_text,
       max(length(j #>> '{check_run,output,text}')) AS longest_check_text,
       max(length(j #>> '{check_run,output,summary}')) AS longest_check_summary
FROM (SELECT event, size, convert_from(body, 'UTF8')::jsonb AS j FROM hub.github_delivery_raw) AS d
GROUP BY event
ORDER BY largest_delivery DESC;
```

V7: Whether webhooks are delivered for actions made with the token of a workflow.
`P-EV` does not settle it, because `hub.github_delivery` stores no sender.
The webhook pages read say nothing about it.

```sql
SELECT event,
       action,
       count(*) AS deliveries
FROM hub.github_delivery_raw
WHERE convert_from(body, 'UTF8')::jsonb #>> '{sender,login}' = 'github-actions[bot]'
GROUP BY event, action
ORDER BY deliveries DESC;
```

V8: Whether GitHub disables a webhook by itself after failed deliveries.
`P-EV` does not settle it: it counts refused deliveries and shows no hook that stopped.
The docs name automatic disabling only for a webhook an OAuth app created in an organization that restricts the app.
The stored deliveries cannot prove the cause of a silence; the query finds the silences to compare with the hook's `active` flag.

```sql
SELECT hook_id,
       count(*) AS deliveries,
       max(gap) AS longest_silence,
       now() - max(received_at) AS silent_since
FROM (SELECT hook_id, received_at, received_at - lag(received_at) OVER (PARTITION BY hook_id ORDER BY seq) AS gap
      FROM hub.github_delivery_raw) AS d
GROUP BY hook_id
ORDER BY silent_since DESC;
```

V9: The exact rate cost of the delivery list and redelivery endpoints.
`P-EV` does not settle it, and no delivery carries a rate limit header, so no query over the stored deliveries can.
The query gives the number of list pages of 100 a full read of one day needs, the figure the cost multiplies; the cost itself shows in the `x-ratelimit-*` headers of one such request.

```sql
SELECT hook_id,
       date_trunc('day', received_at) AS day,
       count(*) AS deliveries,
       ceil(count(*) / 100.0) AS list_pages_of_100
FROM hub.github_delivery_raw
GROUP BY 1, 2
ORDER BY 2 DESC, 1;
```

V10: How the active flag of an App webhook is read.
`P-EV` counts no `ping` delivery, the one payload with `hook.active`.
`S-API` has no `active` in `webhook-config` or `integration`, and `D-TYP` only says the webhook can be deactivated.

```sql
SELECT hook_id,
       headers->>'x-github-hook-installation-target-type' AS hook_kind,
       convert_from(body, 'UTF8')::jsonb #>> '{hook,type}' AS hook_type,
       convert_from(body, 'UTF8')::jsonb #>> '{hook,active}' AS active,
       max(received_at) AS last_ping
FROM hub.github_delivery_raw
WHERE event = 'ping'
GROUP BY 1, 2, 3, 4
ORDER BY last_ping DESC;
```

V11: For which `pull_request` actions `mergeable` is null at delivery, and whether any delivery ever reports a conflict.
`P-EV` does not settle it, because `hub.github_delivery` stores neither field.
`S-EX` shows null and `unknown` for five actions and true and `clean` for nine, from examples of unknown age.

```sql
SELECT action,
       j #>> '{pull_request,mergeable}' AS mergeable,
       j #>> '{pull_request,mergeable_state}' AS mergeable_state,
       count(*) AS deliveries
FROM (SELECT action, convert_from(body, 'UTF8')::jsonb AS j FROM hub.github_delivery_raw WHERE event = 'pull_request') AS d
GROUP BY 1, 2, 3
ORDER BY 1, 4 DESC;
```

V12: How often deliveries arrive out of order and how late.
`P-EV` does not settle it: it counts deliveries and not their order.
The docs say only that it happens.

```sql
SELECT event,
       count(*) AS deliveries,
       count(*) FILTER (WHERE updated_at < max_before) AS older_than_an_earlier_arrival,
       max(received_at - updated_at) AS longest_delay
FROM (SELECT event, received_at, t.updated_at,
             max(t.updated_at) OVER (PARTITION BY event, repository, t.number ORDER BY seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS max_before
      FROM hub.github_delivery_raw,
           LATERAL (SELECT (convert_from(body, 'UTF8')::jsonb #>> '{pull_request,updated_at}')::timestamptz AS updated_at,
                           convert_from(body, 'UTF8')::jsonb #>> '{pull_request,number}' AS number) AS t
      WHERE event = 'pull_request') AS d
GROUP BY event;
```

V13: Whether the `sender` of the delivery a write of the hub causes is the account that wrote, for every family of ADR-2032 S1b.
`P-EV` does not settle it, because `hub.github_delivery` stores no sender.
The pages read for this plan do not say whose account `sender` names for a cancel, whose `workflow_run` `completed` also names the run's `triggering_actor`, nor for a merge, a dispatch or a status an App writes.
The echo of S1b compares the sender with the exit's actor and leaves a cancel out (plan section 8, S1); the query shows, per event and action, how often an App's bot is the sender and how often a cancelled run names another `triggering_actor`.

```sql
SELECT event,
       action,
       j #>> '{sender,login}' LIKE '%[bot]' AS sender_is_a_bot,
       (j #>> '{workflow_run,conclusion}') = 'cancelled'
         AND (j #>> '{workflow_run,triggering_actor,login}') IS DISTINCT FROM (j #>> '{sender,login}') AS cancel_names_another_starter,
       count(*) AS deliveries
FROM (SELECT event, action, convert_from(body, 'UTF8')::jsonb AS j
      FROM hub.github_delivery_raw
      WHERE event IN ('issue_comment', 'pull_request', 'issues', 'push', 'status', 'check_run', 'workflow_run')) AS d
GROUP BY 1, 2, 3, 4
ORDER BY 1, 2, 3, 4;
```
