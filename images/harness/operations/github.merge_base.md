<!-- when: to take the base into a pull request or to resolve its conflicts -->
- `github.merge_base` – take the base into a pull request (every merge is a new head to review): merges the base
  into the pull request's branch
  in `repos/<owner>/<name>` of your workspace with conflict markers (`<<<<<<< pull request (…)`, `||||||| common
  ancestor`, `=======`, `>>>>>>> base (…)`) and lists every conflict with its kind; `up_to_date` means nothing to do.
  It refuses uncommitted changes in that directory (`workspace_dirty`): commit and push the changes that are
  yours first.
  `discard: true` drops them for good, so use it only after an approval: record an open step
  (`person.request`) with the reason `reserved_approval` and wait for the person's written approval, as the
  entry of `person.request` says.
  Resolve every conflict, then request `github.commit` with `"merge": true` (never with `paths`) and push that commit
  to the same branch.
  A conflict without markers (`binary`, `modify_delete`, `type`, `mode`, `protected`) and every
  merged file you changed on purpose need a decision in that commit, for example `"decisions": [{"path": "logo.png",
  "choice": "base"}]` with `head`, `base`, `deleted` or `edited` (for `protected` only `head` or `base`).
  A commit that
  still holds markers (`conflict_markers`) or does not match the prepared merge (`conflicts_unresolved`) is refused; a
  normal commit while a prepared merge is not pushed is `merge_pending`.
  Do not merge or close the pull request unless
  your instruction asks for it; a resolution you are unsure of you decide by section "Work your task through to the
  end" and record in the pull request; only what would change the core the person decided is an open step
  (`person.request`) with the reason `order_conflict`:
  `{"type": "github.merge_base", "params": {"repo": "example-org/example-repo", "number": 42}}`
