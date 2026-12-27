<!-- when: to read why a GitHub Actions job failed -->
- `github.get_job_logs` – the failed jobs of GitHub Actions runs with the steps that failed and the parts of their logs
  around the failures (error annotations, tracebacks, failed tests, the lines before an exit code or a time limit);
  name one run (`run_id`), or the newest runs of a pull request's head (`number`) or of a ref (`ref`), and optionally
  part of a job's name (`job`); `cut` and `truncated` say when something was left out:
  `{"type": "github.get_job_logs", "params": {"repo": "example-org/example-repo", "number": 42}}`
