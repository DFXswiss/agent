<!-- when: to see which GitHub accounts and co-authors you may act with -->
- `github.list_identities` – the GitHub accounts you may act with in this task, the one that applies now and the people
  you may name as co-authors.
  Every other `github.*` type takes the `id` of an account as `github_identity`; `github.commit` also takes accounts as
  `author` and `committer` and the user IDs of people as `co_authors`.
  Prefer an identity whose `signing` is true, because its commits are signed:
  `{"type": "github.list_identities", "params": {}}`
