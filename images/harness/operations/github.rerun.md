<!-- when: to run a finished GitHub Actions run again -->
- `github.rerun` – run the failed jobs of a finished GitHub Actions run of a pull request of this task again, or every
  job with `"failed_only": false`:
  `{"type": "github.rerun", "params": {"repo": "example-org/example-repo", "run_id": 123456789}}`
  A run that did heavy work is refused, also of your own pull request: use `test.run`.
  In a repository the hub does not coordinate also a run of another branch of the repository itself, never a release;
  a run started by hand is refused too, as the hub cannot tell a branch from a tag;
  a run a push started is refused as unknown while the hub cannot know its branch yet, so ask again two minutes after
  the run was made, or because the hub missed a push around it, and then only an admin re-runs it;
  a refusal names its reason and the way that works.
