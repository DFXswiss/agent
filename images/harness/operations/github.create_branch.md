<!-- when: to create a branch, also when the account may only read the repository -->
- `github.create_branch` – create a branch:
  `{"type": "github.create_branch", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "from": "main"}}`
  Start it from the current head of the base branch your pull request will target, never from an older commit.
  When no account of the task may write the repository, the branch goes to a fork by itself and the answer carries
  `fork_notice`: what will not run for it and what helps; keep naming the original repository.
<!-- for: op:github.push -->
  Which base it is, and when to start from another pull request, says the topic `pull-requests`.
<!-- for end -->
