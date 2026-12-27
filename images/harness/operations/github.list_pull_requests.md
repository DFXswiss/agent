<!-- when: to list the pull requests of a repository -->
- `github.list_pull_requests` – list one page of the pull requests of a repository, newest first (`state`, `base`,
  `sort` `created`/`updated`, `direction`, `per_page` and `page` optional):
  `{"type": "github.list_pull_requests", "params": {"repo": "example-org/example-repo", "state": "open", "per_page": 10}}`
