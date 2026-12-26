<!-- when: to see which GitHub accounts and co-authors you may act with -->
- `github.list_identities` – the GitHub accounts you may act with in this task (the task owner's own accounts where
  released to this workgroup, company accounts of the organization, the operator's account), the one that applies now
  and the people you may name as co-authors; every other `github.*` type takes an optional `github_identity` (an `id`
  of this list), and
  `github.commit` also `author`, `committer` (account `id`s), `co_authors` (user IDs of this list) and `signing`
  (`key`, the default; `none` only where the workgroup allows unsigned commits).
  `signing` true in the list means the
  identity's commits are signed; prefer such an identity.
  Never write co-author, sign-off or committer lines into a commit message yourself:
  `{"type": "github.list_identities", "params": {}}`
