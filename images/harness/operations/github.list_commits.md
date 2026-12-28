<!-- when: to read the commits of a pull request and whether each is verified -->
- `github.list_commits` – every commit of a pull request with GitHub's `verification`, to check that all commits of
  yours are verified:
  `{"type": "github.list_commits", "params": {"repo": "example-org/example-repo", "number": 42}}`
