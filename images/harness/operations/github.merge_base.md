<!-- when: to take the base into a pull request or to resolve its conflicts -->
- `github.merge_base` – take the base into a pull request (a merge is a new head; which reviews stay valid
  there: topic `reduced-review`): merges the base into the pull request's branch, also on the account's fork, in
  `repos/<owner>/<name>` of your workspace with conflict markers, and lists every conflict with its kind.
  It refuses uncommitted changes in that directory (`workspace_dirty`): commit and push the changes that are
  yours first.
  `discard: true` drops them for good: use it only after a person's written approval, an open step with the reason
  `reserved_approval` (entry of `person.request`); a subagent reports it to its main agent.
  Resolve every conflict, then request `github.commit` with `"merge": true` (never with `paths`) and push that commit
  to the same branch.
  A conflict without markers and every merged file you changed on purpose need a decision in that commit, for example
  `"decisions": [{"path": "logo.png", "choice": "base"}]`, with `head`, `base`, `deleted` or `edited` (for a protected
  file only `head` or `base`).
  Do not merge or close the pull request unless your instruction asks for it.
  Decide a resolution you are unsure of yourself and record it in the pull request; only one that would change the
  core the person decided is an open step, with the reason `order_conflict`:
  `{"type": "github.merge_base", "params": {"repo": "example-org/example-repo", "number": 42}}`
