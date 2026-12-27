<!-- when: to commit workspace files, an empty initial commit or a prepared merge -->
- `github.commit` – commit the files of `repos/<owner>/<name>` in your workspace to a branch; the branch itself moves
  only with `github.push`.
  `allow_empty` makes the first, empty commit of a new pull request.
  `merge` commits a merge that `github.merge_base` prepared (its entry says how).
  Never write co-author, sign-off or committer lines into a commit message yourself: `co_authors` and `committer`
  name them (entry of `github.list_identities`).
  Every commit must be signed: after `identity_unavailable` commit again with the `github_identity` the refusal names,
  never with `"signing": "none"`:
  `{"type": "github.commit", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "message": "Fix a typo in the README.", "paths": ["README.md"]}}`
