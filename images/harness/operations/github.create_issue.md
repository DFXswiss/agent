<!-- when: to open an issue -->
- `github.create_issue` – open an issue (`body` and `labels` optional); the result names its number and URL:
  `{"type": "github.create_issue", "params": {"repo": "example-org/example-repo", "title": "Login fails on Safari", "body": "Steps to reproduce: …", "labels": ["bug"]}}`
