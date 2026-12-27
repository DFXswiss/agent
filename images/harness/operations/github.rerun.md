<!-- when: to run a finished GitHub Actions run of a pull request of the task again -->
- `github.rerun` – run the failed jobs of a finished GitHub Actions run of a pull request of this task again, or every
  job with `"failed_only": false`:
  `{"type": "github.rerun", "params": {"repo": "example-org/example-repo", "run_id": 123456789}}`
