<!-- when: to start a subagent for a part of the task -->
- `subagent.request` – ask the platform to start a subagent session for a part of this task; `prompt` is its first
  instruction.
  `profile` is a rights profile such as `development`, `review`, `merge`, `security` or `read_only`, never with more
  than you may do yourself.
  For Review 1 name the `profile` `review`, the `pull_request` and no `model_id`: it runs on the agent program that
  implemented that pull request (topic `reviews`):
  `{"type": "subagent.request", "params": {"purpose": "Review 1 of pull request 42", "prompt": "Review the changes of pull request 42 in example-org/example-repo and list every defect.", "profile": "review", "pull_request": {"repo": "example-org/example-repo", "number": 42}}}`
