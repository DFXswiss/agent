<!-- when: to move a branch to a commit you made -->
- `github.push` – move the branch to a commit that `github.commit` of this task made (fast-forward only).
  Check the `verification` of every commit in the answer: one with `verified` false is a defect - name it in your
  answer and do not ask for a review of it:
  `{"type": "github.push", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "commit_sha": "0123456789abcdef0123456789abcdef01234567"}}`
