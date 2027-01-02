# Contributing

- One change, one pull request against `develop`; it opens as a draft.
- Whoever wrote a change does not review it: Review 1 is a session of its own with the profile `review`, and it records its verdict at exactly the head it read.
- A new commit makes the review void.
- A pull request leaves draft once Review 1 is clean at its current head and its checks are green.
- A finding is repaired by a session that may write, never by the one that reviewed.
- Every function that takes both the pairing lock and the audit lock takes the pairing lock first.
