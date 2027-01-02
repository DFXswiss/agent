<!-- when: to start a subagent for a part of the task -->
- `subagent.request` – start a subagent for a part of this task; `prompt` is its first instruction.
  `profile` is a rights profile such as `development`, `review`, `merge`, `security`, `read_only`, never wider than yours.
  `early_compaction` `false` leaves the compaction of its conversation to its agent program, `true` compacts it earlier;
  without it the subagent follows the choice of the task.
  For Review 1 name `profile` `review`, `pull_request` and no `model_id`: it runs on the implementer's agent program
  (topic `reviews`):
  `{"type": "subagent.request", "params": {"purpose": "Review 1 of #42", "prompt": "Review #42 and list every defect.", "profile": "review", "pull_request": {"repo": "example-org/example-repo", "number": 42}}}`
