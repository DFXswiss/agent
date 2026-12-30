<!-- when: to read the to-do list of the task -->
<!-- switch: task_todos -->
- `task.todo_list` – the to-do list of your own task, at most 50 by position (`after` takes the `next_after` of the page
  before); an open to-do keeps your task from being finished:
  `{"type": "task.todo_list", "params": {}}`
  With `text_state` `review_summary` the `text` is the whole review; `finding_position` counts the finding there.
<!-- switch end -->
