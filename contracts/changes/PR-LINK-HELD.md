# PR-LINK-HELD – a link whose auto-merge is not in effect says why and who set it

A link of a pull request that is set `off`, or whose task is closed, showed `auto_merge` with `state` and `reason` null (ADR-695).
Nobody saw who had set it, and an `off` of another link of the same pull request showed as if it were the link's own.
This contract names what holds it beside that answer.

## Rows of the linked pull requests

- `pr_link_row` (`GET /v1/workgroups/{wg}/pr-links`), the read of one link and the `link` of the answers about who worked on a pull request carry `auto_merge_held` (`pr_link_auto_merge_held`).
- It is absent where `auto_merge` says everything, for a link that ended, and from an older hub.
- `auto_merge` itself does not change: `state` and `reason` stay null where they were.

| `kind` | When | Fields |
|---|---|---|
| `off` | a link of the pull request is set `off` | `link`, `by`, `at`, `via`, `task_id`, `reason` |
| `task_closed` | the task of the link is closed | `at`, `reason` |
| `rules_release` | the head waits for the release of its rules documents (ADR-4767) | `head_sha`, for the command that releases exactly it |

- `link` says whose link it is: `own`, `other` in the same workgroup, or `other_workgroup`.
- `by` is the person who set it, and `via` how: `person`, `session`, or null for a setting of before this change.
- `by` is null only for `other_workgroup`, and only for a reader who sees the workgroup through a support release and not as a member (ADR-096): they learn that another workgroup's link holds it, not whose it is.
- `task_id` is the task of that link, null only for `other_workgroup`.
- `reason` is the last reason the hub stored while it still decided the link, null without one or where it is the stop of an older head.
- Where several links are set `off`, the link's own setting is named, then the newest of the same workgroup, then any one of another workgroup.
- The job `contexts.link_states` works it out and stores it in `hub.pr_link_state.shown`; no request reads who holds a link (KONZEPT E-101).
- A request that stores a row keeps the field while the link's `auto_merge` is the same and it changed no setting, and leaves it out otherwise; the pass it wakes after its commit stores it and sends `pr_links`.
- It explains and decides nothing: a merge reads the settings themselves.

## Audit

- `pr.auto_merge_setting` carries `via` in its detail: `session` where a session set the link, `person` otherwise.
- It is optional in the contract, so the older rows stay valid.
- `actor_kind` stays `user`: a session acts for its person.
- A person who sets what a session had set confirms it: the row takes that person, the time and `person`, with an audit row of its own.

## Order of the rollout

- The field stands beside `auto_merge` and not inside it: released clients refuse a row whose `auto_merge` holds a key they do not know, and ignore a key of the row they do not know.
- So the hub may be first, and a client that knows the field shows the old words while the hub does not send it.
- A client shows the row without the explanation where it does not know the form of the field.
- The answer of `PUT …/auto-merge` does not carry it; the page reads the row again after the frame `pr_links`.

The migrations `20270101060002_auto_merge_setting_lock_order.sql` and `20270102151500_pr_link_auto_merge_via.sql` add the column `set_via` to `hub.pr_link_auto_merge`.
There is no feature switch.
