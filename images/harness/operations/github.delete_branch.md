<!-- when: to delete a branch, for example after its pull request was merged -->
- `github.delete_branch` – delete a branch while its head is exactly `expected_sha`; another head is refused and named:
  `{"type": "github.delete_branch", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "expected_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"}}`
  The answer names that commit (`github.create_branch` from it restores the branch) and the repository's open pull
  requests with the branch as head, which GitHub closes, or as base.
  Pull requests another repository has open from a fork's branch stay unnamed: read them there before you delete.
