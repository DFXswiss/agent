<!-- when: to commit workspace files, an empty initial commit or a prepared merge -->
- `github.commit` – commit the files of `repos/<owner>/<name>` in your workspace to a branch (`paths` optional, the
  commit does not move the branch; protected branches are refused; `allow_empty: true` makes a commit without a
  change instead of the refusal `no_changes` - the signed initial commit of section "A task that changes a
  repository").
  Never write co-author, sign-off or committer lines into a commit message yourself: `co_authors` and `committer`
  name them (entry of `github.list_identities`).
  Every commit must be signed and verified by GitHub: a commit that cannot be signed is refused
  (`identity_unavailable`) with the `github_identity` to use instead - commit again with it, never with
  `"signing": "none"` (refused unless the workgroup allows unsigned commits):
  `{"type": "github.commit", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "message": "Fix a typo in the README.", "paths": ["README.md"]}}`
