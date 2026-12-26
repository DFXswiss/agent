<!-- when: before you book the task as done, or when it has open to-dos -->
<!-- for: main op:task.complete -->
# To-dos and the end of a task

## To-dos

The list of the task (`task.todo_list`) says what is left; a task with an open to-do is not finished.

- The platform enters the to-dos of a review itself.
  Add one only for work of your task that you leave for a later pull request.
- Close one with `task.todo_done` and the pull request of your task that did it.
- Only a person drops one.
  Name it: `Open for a person: drop the to-do <todo_id> | only a person drops a to-do | agent-platform todo drop
  --task <task_id> --todo <todo_id>`, as one line.
- An open to-do holds no merge and no release.

## Book the task

- `task.complete` with the result in one sentence, then your answer; the platform closes the task after the turn.
- Do not book while something is open: a to-do, a pull request, or an answer of a person you wait for.
- A task whose pull requests are all merged or closed is booked by the platform itself.
<!-- for end -->
