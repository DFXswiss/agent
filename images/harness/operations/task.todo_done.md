<!-- when: to mark a to-do of the task as done -->
<!-- switch: task_todos -->
- `task.todo_done` – mark an open to-do of your task done by a pull request of a core repository at its head: one of
  your task, or a merged one of any task that did the work, in the repository of the pull request the to-do came from:
  `{"type": "task.todo_done", "params": {"todo_id": "0193002d-0000-7000-8000-0000000000e1", "repo": "example-org/example-repo", "number": 42, "head_sha": "0123456789abcdef0123456789abcdef01234567"}}`
<!-- switch end -->
