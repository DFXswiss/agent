<!-- when: to read the checks of a commit or branch, or to wait for them -->
- `github.get_checks` – the check runs and statuses of a commit or branch with one `state`.
  To wait for CI, give `wait_seconds` right after the push instead of asking again and again: a commit without checks
  yet is waited for too.
  `wait_ended` says why it answered: after `no_checks` the commit runs no CI, after `restart` ask again:
  `{"type": "github.get_checks", "params": {"repo": "example-org/example-repo", "ref": "fix-typo", "wait_seconds": 1800}}`
