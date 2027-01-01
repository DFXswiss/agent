<!-- when: to assign who repairs an ignored test result or response time -->
- `task.capture` – assign who repairs one ignored entry of a core repository's list of test results or response times;
  your own task never waits for that repair.
  A new task starts by itself at once, so its title alone says what to repair: its session cannot read the text.
  An existing one without a session starts an hour later, while the entry is ignored on `develop`.
  Name exactly one target: `title` and `text` for a new task of your workgroup for your task's owner, `task_id` for an
  open one, or `number` for an open pull request of the same repository, both of your workgroup.
  An entry has at most one open target: while one is open, the answer names it with `existing` true and nothing is
  captured or changed; once it is closed or merged, assign the entry again:
  `{"type": "task.capture", "params": {"repo": "example-org/example-repo", "list": "test-results", "entry": "hub/tasks", "title": "Repair the test run hub/tasks", "text": "The run is red on develop as well: two tests of the queue fail."}}`
