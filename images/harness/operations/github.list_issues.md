<!-- when: to list the issues of a repository -->
- `github.list_issues` – list one page of the issues of a repository, newest first (`state` `open` by default, or
  `closed`, `all`; `labels`, `sort` `created`/`updated`/`comments`, `direction` `desc`/`asc`, `per_page` up to 100 and
  `page` optional).
  `per_page` and `page` count issues (pull requests are left out); ask for `next_page` while it is
  set.
  When `truncated` comes with a `note`, the list was too long to read that far: follow the note.
  The newest issue
  is the first entry of `{"repo": "example-org/example-repo"}`:
  `{"type": "github.list_issues", "params": {"repo": "example-org/example-repo", "state": "open", "labels": ["bug"], "per_page": 10}}`
