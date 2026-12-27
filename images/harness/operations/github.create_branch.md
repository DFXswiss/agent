<!-- when: to create a branch, also when the account may only read the repository -->
- `github.create_branch` – create a branch from a branch, tag or commit:
  `{"type": "github.create_branch", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "from": "main"}}`
  When the GitHub account may only read the repository (the roles read or triage), `github.create_branch`,
  `github.commit` and `github.push` go to the account's fork by themselves: the platform finds the fork (also under
  another name) or creates it when the repository allows forks, brings the fork's base branch up to date first, and
  `github.create_pull_request` then opens the pull request from the fork.
  Always name the original repository; the
  result names the fork it used (`fork`).
  When no fork can be used, the answer is `repo_read_only` at once with the
  missing right and what a person can do; do the work that needs no write first, then record an open step
  (`person.request`) with the reason `missing_access` instead of trying another way.
  When the account may write the repository, the branch and the pull request are in the repository itself.
  A
  conflict of a pull request from the task's own fork branch is merged on that branch like any other.
  Start a new branch from the current head of the base branch your pull request will target, as a rule the
  repository's working branch (section "A task that changes a repository").
  Where the platform checks this, it may refuse a starting point that does not merge into the current head of the
  working branch without conflicts with `head_conflicts_with_base`, which names the conflicting files, or with
  `mergeability_unknown` when that cannot be told; nothing is created then: when your pull request will target the
  working branch, create the branch from its current head instead (for work that needs another pull request's code,
  section "A task that changes a repository" says what to do); when it will target another base, check by the
  repository's rules which base the change belongs to, decide by section "Work your task through to the end" and
  record why, and record an open step (`person.request`) with the reason `order_conflict` only when the person's order
  names that other base; after `mergeability_unknown` request it again later, or, when your pull request will target
  the working branch, create the branch from its current head, which needs no merge check.
