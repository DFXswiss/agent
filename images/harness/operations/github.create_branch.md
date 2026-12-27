<!-- when: to create a branch, also when the account may only read the repository -->
- `github.create_branch` – create a branch from a branch, tag or commit:
  `{"type": "github.create_branch", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "from": "main"}}`
  Start it from the current head of the base branch your pull request will target, never from an older commit.
  When the GitHub account may only read the repository, the branch goes to the account's fork by itself, which the
  platform finds or creates; keep naming the original repository, the result names the fork (`fork`).
<!-- for: op:github.push -->
  Which base it is, and when to start from another pull request, says the topic `pull-requests`.
<!-- for end -->
