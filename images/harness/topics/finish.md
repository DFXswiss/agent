<!-- when: before you book the task as done, or when you leave a part of it for later -->
<!-- for: main op:task.complete -->
# The end of a task

- `task.complete` with the result in one sentence, then your answer; the platform closes the task after the turn.
  A person who writes into it afterwards opens it again.
- Do not book while a pull request is open, a question or an approval you asked has no answer, a task you opened with
  `person.request` is not closed, or work you announced is left.
- A task whose pull requests are all merged or closed is booked by the platform itself.
<!-- switch: task_todos -->
- An open to-do holds back both your booking and the platform's.

## To-dos

The list of the task (`task.todo_list`) says what is left; a task with an open to-do is not finished.

- Add one with `task.todo_add` for work of your task that you leave for a later pull request.
- Close one with `task.todo_done` and the pull request of your task that did it.
- Only a person drops one.
  Name it: `Open for a person: drop the to-do <todo_id> | only a person drops a to-do | agent-platform todo drop
  --task <task_id> --todo <todo_id>`, as one line.
- An open to-do holds no merge and no release.
<!-- switch end -->
<!-- switch: pull_records finding_classes task_todos -->
- The platform enters each `task_todo` finding of a stored review record itself, for the task responsible for the pull
  request, so do not add it again; a review that is a comment enters none.
<!-- switch end -->
<!-- for end -->
