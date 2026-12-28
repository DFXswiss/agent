<!-- when: to take the base into a pull request or to resolve its conflicts -->
- `github.merge_base` – take the base into a pull request (a merge is a new head; which reviews stay valid
  there: topic `reduced-review`): merges the base into the pull request's branch, also on the account's fork, in
  `repos/<owner>/<name>` of your workspace with conflict markers, and lists every conflict with its kind.
  It refuses uncommitted changes in that directory (`workspace_dirty`): commit and push your own changes first.
  `discard: true` replaces the whole directory for good, also changes the refusal does not name.
  So compare the whole directory with the branch first and push to a branch of its own whatever you did not write or
  the task still needs; discard only when nothing of that is left there alone.
  Resolve every conflict, then request `github.commit` with `"merge": true` (never with `paths`) and push that commit
  to the same branch.
  A conflict without markers and every merged file you changed on purpose need a decision in that commit, for example
  `"decisions": [{"path": "logo.png", "choice": "base"}]`, with `head`, `base`, `deleted` or `edited` (for a protected
  file only `head` or `base`).
  Do not merge or close the pull request unless your instruction asks for it.
  Decide a resolution you are unsure of yourself and record it in the pull request; where the sides exclude each other,
  keep what the newest order of a person decided:
  `{"type": "github.merge_base", "params": {"repo": "example-org/example-repo", "number": 42}}`
