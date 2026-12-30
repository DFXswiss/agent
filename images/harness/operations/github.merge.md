<!-- when: to ask the hub to merge a finished pull request of the task -->
- `github.merge` – ask the hub to merge a finished pull request of your own task at exactly `head_sha`.
  Its executor merges once every condition holds at that head, never your work VM or a device.
  The result names a request, no merge: `github.get_pull_request` shows the merge.
  Request none for a pull request stacked on another open one: topic `reviews`.
  A refusal names its reason: after `stale_head` ask again for the new head, and never try to grant what `no_grant`
  misses yourself:
  `{"type": "github.merge", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
<!-- for: !hosted !analysis -->
  When to ask: topic `merge`.
<!-- for end -->
<!-- switch: hub_self_merge -->
  Whether the hub waits for Review 2 (waiting reason `review2`) says `docs/a38.md` of DFXswiss/agent, "Which reviews
  Ready and a merge need".
  It reads a setting of the organization per repository and target branch, which only an admin changes and
  `agent-platform repo merge-rule list` shows.
  An admin may also release one pull request or one task there; no session sets that release.
<!-- switch end -->
