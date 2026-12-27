<!-- when: to close, reopen or edit an issue, or to close a pull request -->
- `github.update_issue` – close or reopen an issue (`state_reason` only together with `state`), change its title or
  text or replace its labels; name at least one of `state`, `title`, `body` and `labels`.
  On a pull request's number
  it takes `state` alone and closes or reopens the pull request.
  What no text may name says the entry of `github.comment`: read it before you write one:
  `{"type": "github.update_issue", "params": {"repo": "example-org/example-repo", "number": 17, "state": "closed", "state_reason": "completed"}}`
