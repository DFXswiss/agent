<!-- when: to assign who repairs an ignored test result or response time -->
- `task.capture` – assign who repairs one ignored entry of a core repository's list of test results (`list`
  `test-results`) or response times (`response-times`); `entry` is the entry's name exactly as in the first column of
  the list.
  Name exactly one target: `title` and `text` for a new task, captured in your own workgroup for your task's owner
  (what is to be repaired, with the evidence); or `task_id` of an existing open task; or `number` of an existing open
  pull request of the same repository, both of your own workgroup.
  An entry has at most one open target: while one is open, the result names it with `existing` true and nothing is
  captured or changed; once it is closed or merged, the entry is assigned to nobody and you can assign it again.
  The result's `target` is `{"kind": "task", "task_id": …}` (`task_id` null for a task of a workgroup your task's owner
  does not read) or `{"kind": "pull", "repo": …, "number": …}`.
  `not_found` means that the repository is no core repository of the organization or the named target is not open or not
  of your workgroup.
  Your own task never waits for the target.
  A new assignment is refused with `limit_exceeded` while 50 of the newest 200 your task made have an open target:
  `{"type": "task.capture", "params": {"repo": "example-org/example-repo", "list": "test-results", "entry": "hub/tasks", "title": "Repair the test run hub/tasks", "text": "The run is red on develop as well: two tests of the queue fail."}}`
