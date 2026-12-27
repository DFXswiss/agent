<!-- when: to open a pull request, also one that builds on another one -->
- `github.create_pull_request` – open a pull request (`draft` optional; `body` is the summary the comment rules ask
  for, a pull request without one is refused):
  `{"type": "github.create_pull_request", "params": {"repo": "example-org/example-repo", "head": "fix-typo", "base": "main", "title": "Fix a typo in the README", "body": "One word.", "draft": true}}`
  The rules of its title and its text stand in the entry of `github.comment`: read it before you write them.
  Open the pull request against the base branch, also for stacked work (section "A task that changes a repository").
  Where the platform checks this, it may refuse a head that does not merge into the current head of the given base
  without conflicts with `head_conflicts_with_base`, which names the conflicting files; no pull request is opened
  then: create a new branch from the current base and carry your own change over.
  When the head is not your own change but a release or default branch merged back into the working branch (a
  back-merge), such a refusal needs a person: record an open step (`person.request`) with the reason
  `missing_access`.
  Stack only as section "A task that changes a repository" says: when your work is impossible without another pull
  request's unmerged code and that pull request is free of conflicts (`mergeable` freshly read true), branch from it,
  name it under `Depends on` and still open your pull request against the base branch.
  `mergeability_unknown` means the platform could not tell whether the head merges without conflicts; nothing was
  created, so request it again later or start from the current base.
