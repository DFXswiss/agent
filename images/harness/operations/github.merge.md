<!-- when: to ask the hub to merge a finished pull request of the task -->
- `github.merge` – ask the hub to merge a finished pull request of your own task at exactly `head_sha`.
  Its executor merges once every condition holds at that head; nothing merges in your work VM or on a device.
  The result names the request (`request_id`, `state`) and no merge: read the pull request again
  (`github.get_pull_request`) to see it.
  Request none for a pull request stacked on another open one: topic `reviews`.
  A refusal names its reason: after `stale_head` ask again for the new head, and never try to grant what `no_grant`
  misses yourself:
  `{"type": "github.merge", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
<!-- for: !hosted !analysis -->
  When to ask, and when the hub merges without it, says the topic `merge`.
<!-- for end -->
<!-- switch: hub_self_merge -->
  Whether the hub waits for Review 2 is a setting of the organization per repository and target branch, which only an
  admin changes; `agent-platform repo merge-rule list` shows it, and without a rule both reviews hold the merge.
  Where Review 2 follows the merge, for every pull request or only for those of admins, Ready and the merge need Review
  1 alone: still run Review 2 of the same head, and repair what it finds after the merge in one later pull request.
  A merge blocker Review 2 has already recorded at the head holds both there as well.
  The waiting reason `review2` means that Review 2 holds the merge.
<!-- switch end -->
