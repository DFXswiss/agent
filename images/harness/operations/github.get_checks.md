<!-- when: to read the checks of a commit or branch, or to wait for them -->
- `github.get_checks` – the check runs and statuses of a commit or branch with one `state` (`success`, `failure`,
  `pending`, `none`).
  To wait for CI, give `wait_seconds` (up to 1800) instead of asking again and again: the operation
  answers once the checks are no longer `pending` (GitHub tells the platform), and the notice `operation.finished`
  tells you; `wait_ended` says why it answered (`finished`; `no_checks`: the commit still has no check, it runs no
  CI; `timed_out`; or `restart`: ask again).
  Ask right after the push: a commit without checks yet is waited for too:
  `{"type": "github.get_checks", "params": {"repo": "example-org/example-repo", "ref": "fix-typo", "wait_seconds": 1800}}`
