<!-- when: to start a subagent for a part of the task -->
- `subagent.request` – ask the platform to start a subagent session for a part of this task (`model_id` optional;
  `profile` starts it with a rights profile such as `development`, `review`, `merge`, `security` or `read_only`,
  never with more than you may do yourself); the prompt is its first instruction and the result names its
  `session_id`:
  `{"type": "subagent.request", "params": {"purpose": "Review pull request 42", "prompt": "Review the changes of pull request 42 in example-org/example-repo and list every defect."}}`
