<!-- when: to move a branch to a commit you made -->
- `github.push` – move the branch to a commit created by `github.commit` of this task (fast-forward only).
  The result
  names GitHub's `verification` (`verified`, `reason`) of every commit the push brought (`commits`): check it after
  each push; a commit with `verified` false is a defect - name it in your answer and do not ask for a review of it:
  `{"type": "github.push", "params": {"repo": "example-org/example-repo", "branch": "fix-typo", "commit_sha": "0123456789abcdef0123456789abcdef01234567"}}`
