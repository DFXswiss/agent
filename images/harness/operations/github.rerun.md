<!-- when: to run a finished GitHub Actions run of a pull request of the task again -->
- `github.rerun` – re-run a finished GitHub Actions run of a pull request of this task: its failed jobs, or every job
  with `failed_only: false`; a run of another pull request or one that still runs is refused (`rights_denied`):
  `{"type": "github.rerun", "params": {"repo": "example-org/example-repo", "run_id": 123456789}}`
