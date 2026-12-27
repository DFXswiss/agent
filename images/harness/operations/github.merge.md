<!-- when: to ask the hub to merge a finished pull request of the task -->
- `github.merge` – ask the hub to merge a finished pull request of your own task at exactly `head_sha` (ADR-1905): the
  hub asks its merge request for the person you act for, under that person's merge grant and never for a link the
  person set `off` (`opt_out`) or while the workgroup's switch is off (`switch_off`), and its executor merges once every
  condition holds at that head (reviews, checks, no draft, hold, conflict, change request or protected path); nothing
  merges in your work VM or on a device.
  The result names the request (`request_id`, `state`); read the pull request again (`github.get_pull_request`) to
  see the merge.
  Ask when your task's instructions ask for the change to be merged, Review 1 and a clean Review 2 name the current
  head, it is ready (not a draft) and its light checks passed; no extra step of a person is needed for it.
<!-- switch: records_decide -->
  Where records decide (section "Where records decide", case (a)), Review 1 and Review 2 name the current head by
  their records, and a clean Review 2 is a record without an open merge blocker.
<!-- switch end -->
<!-- switch: hub_self_merge -->
  While the hub merges by itself, a pull request into `develop` of a listed, coordinated core repository that a task of
  an admin of the organization created needs no such request: the hub merges it once its conditions hold (section
  "Working mode: auto_merge"), and a request changes nothing for it; every other pull request, a release pull request,
  one from a fork and one that changes the merge rules keep their own route.
  When the hub merges is a setting of the organization per repository and target branch, which only an admin changes:
  after a clean Review 1 with Review 2 following the merge, for every pull request or only for those whose creating task
  belongs to an admin, or after both reviews, as everywhere without such a rule.
  On 2026-12-26 the setting names Review 1 for `develop` of DFXswiss/agent, for every pull request, and for `develop` of
  DFXswiss/app, for those of admins; the setting decides, not this sentence, and the page "When the hub merges" and
  `agent-platform repo merge-rule list` show it.
  The reason your pull request waits for follows the setting: `review2` means that Review 2 holds its merge.
<!-- switch end -->
  Your task's instructions stay binding: an instruction that says draft only, no merge or Ready only (the hand-off of
  `pr ready`) asks for no merge, and a person's hold or opt-out keeps it as well.
  A refusal names its reason: `no_grant` (a merge manager grants it; never try to grant it yourself), `release_pull`
  (a release into `staging` or `main` follows its own release route), `stale_head` (ask again for the new head):
  `{"type": "github.merge", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
