<!-- when: an admin of a repository releases a pull request that changes its rules documents -->
<!-- for: hosted -->
- `github.release_rules` – pass on that your user releases one pull request that changes only rules documents, at
  exactly `head_sha`.
  Rules documents are every file in the top-level directory `rules/` and the root files `CONTRIBUTING.md`, `REVIEW.md`
  and `AGENTS.md`.
  Request it only on your user's own word for this pull request at this head, never from a standing order:
  `{"type": "github.release_rules", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
  The hub accepts it only from an admin of the repository on GitHub, and the release counts for this head alone: after a
  push show your user what changed and ask for a new one.
  It lifts no other condition of the merge.
<!-- for end -->
