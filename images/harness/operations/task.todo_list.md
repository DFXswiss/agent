<!-- when: to read the to-do list of the task -->
<!-- switch: task_todos -->
- `task.todo_list` – the to-do list of your own task, 50 by position (`after` the `next_after` of the page before),
  with each to-do's state and the count of open ones; an open to-do keeps your task from being finished
  (`task.complete` is refused while one is open):
  `{"type": "task.todo_list", "params": {}}`
<!-- switch end -->
