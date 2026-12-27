<!-- when: to read a pull request, its state, its body or its files -->
- `github.get_pull_request` – read a pull request: its state, draft, head, base, `mergeable` and the state of the head's
  checks; `"brief": false` adds body, files and comments (long for a large pull request: only when you need them):
  `{"type": "github.get_pull_request", "params": {"repo": "example-org/example-repo", "number": 42}}`
  Every answer fits what you can read: a long body continues with `body_offset`, the `body_next_offset` of the answer,
  until that is null (`body_offset` asks for the full answer by itself; with `"brief": true` it is refused).
  Never read GitHub without the platform from a work VM or a browser instead: its limit per address soon makes you
  wait.
