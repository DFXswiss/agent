<!-- when: to create a branch, also when the account may only read the repository -->
- `github.create_branch` – create a branch:
  `{"type": "github.create_branch", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "from": "main"}}`
  Start it from the current head of the base branch your pull request will target, never from an older commit.
  When no account of the task may write there, it goes to a fork, and `fork_notice` says what will not run.
<!-- for: op:github.push -->
  Which base it is, and when to start from another pull request, says the topic `pull-requests`.
<!-- for end -->
