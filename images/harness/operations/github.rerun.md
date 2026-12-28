<!-- when: to run a finished GitHub Actions run again -->
- `github.rerun` – run the failed jobs of a finished GitHub Actions run of a pull request of this task again, or every
  job with `"failed_only": false`:
  `{"type": "github.rerun", "params": {"repo": "example-org/example-repo", "run_id": 123456789}}`
  In a repository the hub does not coordinate also a run of another branch of the repository itself, never a release;
  a run started by hand is refused too, as nothing tells the hub whether it ran on a branch or a tag;
  a refusal names its reason and the way that works.
