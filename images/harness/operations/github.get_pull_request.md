<!-- when: to read a pull request, its state, its body or its files -->
- `github.get_pull_request` – read a pull request: its state, draft, head, base, `mergeable` and the state of the head's
  checks.
  Ask for body, files and comments with `"brief": false` only when you need them, because they are long:
  `{"type": "github.get_pull_request", "params": {"repo": "example-org/example-repo", "number": 42}}`
