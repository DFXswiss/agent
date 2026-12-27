<!-- when: to open a pull request, also one that builds on another one -->
- `github.create_pull_request` – open a pull request (`draft` optional; `body` is the summary the comment rules ask
  for, a pull request without one is refused):
  `{"type": "github.create_pull_request", "params": {"repo": "example-org/example-repo", "head": "fix-typo", "base": "main", "title": "Fix a typo in the README", "body": "One word.", "draft": true}}`
  The rules of its title and its text stand in the entry of `github.comment`: read it before you write them.
  Open it against the base branch, also when it builds on another pull request.
<!-- for: op:github.push -->
  The steps before and after it, and work on top of another pull request: topic `pull-requests`.
<!-- for end -->
