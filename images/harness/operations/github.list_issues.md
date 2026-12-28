<!-- when: to list the issues of a repository -->
- `github.list_issues` – list the issues of a repository, newest first.
  `per_page` and `page` count issues (pull requests are left out); go on while `next_page` is set, and follow the `note`
  of a list that was too long to read that far:
  `{"type": "github.list_issues", "params": {"repo": "example-org/example-repo", "state": "open", "labels": ["bug"], "per_page": 10}}`
