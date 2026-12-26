<!-- when: when a to-do of the task should be dropped, which only a person does -->
<!-- switch: task_todos -->
- `task.todo_drop` – only a person drops a to-do; a session's request is denied, so finish the rest of your work and
  name the to-do in your last answer as one line `Open for a person: drop the to-do <todo_id> | only a person drops a
  to-do | agent-platform todo drop --task <task_id> --todo <todo_id>`:
  `{"type": "task.todo_drop", "params": {"todo_id": "0193002d-0000-7000-8000-0000000000e1"}}`
<!-- switch end -->
