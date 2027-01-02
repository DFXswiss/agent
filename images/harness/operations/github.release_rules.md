<!-- when: an admin of a repository releases a pull request that changes its rules documents -->
- `github.release_rules` – the hosted orchestrator alone passes on that its user, an admin of the repository's
  organization or of the repository on GitHub, releases one rules pull request (reason `rules_release`) at exactly
  `head_sha`; a push ends the release:
  `{"type": "github.release_rules", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
