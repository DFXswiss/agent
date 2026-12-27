<!-- when: to report the result of a security scan -->
- `security.report` – report the structured result of a security scan you ran with `test.run` (kind `security`):
  `{"type": "security.report", "params": {"repo": "example-org/example-repo", "ref": "fix-typo", "tool": "semgrep", "passed": true, "findings": {"critical": 0, "high": 0, "medium": 1, "low": 2, "info": 0}, "run_id": "tr-0123456789ab"}}`
