<!-- when: to read the to-do list of the task -->
<!-- switch: task_todos -->
- `task.todo_list` – the to-do list of your own task by position, at most 50 and 32 KiB a page (`after` takes the
  `next_after` of the page before, until it is null); an open to-do keeps your task from being finished:
  `{"type": "task.todo_list", "params": {}}`
  At `review_summary`, `text` is the whole review, or names the position of the to-do on the page that holds it.
<!-- switch end -->
