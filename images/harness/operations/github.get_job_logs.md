<!-- when: to read why a GitHub Actions job failed -->
- `github.get_job_logs` – why GitHub Actions jobs failed: the steps that failed and the parts of their logs around the
  failures.
  Name one run (`run_id`), or for the newest runs a pull request (`number`) or a `ref`:
  `{"type": "github.get_job_logs", "params": {"repo": "example-org/example-repo", "number": 42}}`
