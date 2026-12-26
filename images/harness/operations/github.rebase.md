<!-- when: to bring your pull-request branch of a fork up to date where a rebase is allowed -->
- `github.rebase` – bring your own pull-request branch of a fork up to date: the platform replays its commits onto a
  branch of the repository the fork was made from, signs every new commit and moves the branch with force only while
  it is still where it was read (a lease; `expected_sha` pins it).
  Only a branch whose head this task created; a
  conflict moves nothing and names the paths - resolve it in the workspace, commit, push and rebase again (`upstream`
  and `expected_sha` optional).
  The result names GitHub's `verification` of every commit it wrote (`written`): check
  it after each rebase as after a push; a commit with `verified` false is a defect - tell the person.
  Use it only
  where the repository's rules allow a rebase with a forced push; a conflict with the base is fixed with a signed
  merge commit (`github.merge_base`), never with a rebase.
  A stacked branch whose lower pull request was merged is brought over with `github.merge_base` too, never with
  `github.rebase`, also on a fork (section "A task that changes a repository"):
  `{"type": "github.rebase", "params": {"repo": "example-user/example-repo", "branch": "fix-typo", "onto": "develop"}}`
