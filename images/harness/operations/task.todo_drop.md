<!-- when: when a to-do of the task should be dropped, which only a person does -->
<!-- switch: task_todos -->
- `task.todo_drop` – only a person drops a to-do; a session's request is denied, so do the work it names and mark
  it done; when it does not apply any more, write "The to-do <ID> does not apply any more." in your last answer and
  the reason in the next sentence:
  `{"type": "task.todo_drop", "params": {"todo_id": "0193002d-0000-7000-8000-0000000000e1"}}`
<!-- switch end -->
