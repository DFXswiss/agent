<!-- when: to bring your pull-request branch of a fork up to date where a rebase is allowed -->
- `github.rebase` – bring your own pull-request branch of a fork up to date: the platform replays its commits onto a
  branch of the repository the fork was made from, signs them and moves the branch with force only while it is still
  where it was read (`expected_sha` pins it).
  Use it only where the repository's rules allow a rebase with a forced push.
  A conflict with the base, and a stacked branch whose lower pull request was merged, take `github.merge_base` instead,
  also on a fork.
  Check the `verification` of every commit in the answer as after a push: one with `verified` false is a defect - name
  it in your answer:
  `{"type": "github.rebase", "params": {"repo": "example-user/example-repo", "branch": "fix-typo", "onto": "develop"}}`
