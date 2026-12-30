<!-- when: to read the to-do list of the task -->
<!-- switch: task_todos -->
- `task.todo_list` – the to-do list of your own task, at most 50 by position (`after` takes the `next_after` of the page
  before); an open to-do keeps your task from being finished:
  `{"type": "task.todo_list", "params": {}}`
  Each to-do carries its `text`; with `text_state` `review_summary` it is the whole summary of the review it came from,
  and `finding_position` counts its finding there.
<!-- switch end -->
