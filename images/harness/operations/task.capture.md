<!-- when: to assign who repairs an ignored test result or response time -->
- `task.capture` – assign who repairs one ignored entry of a core repository's list of test results or response times;
  your own task never waits for that repair.
  A new task starts at once and sees only its title, so name the repair there.
  Name exactly one target: `title` and `text` for a new task for your task's owner, `task_id` for an open one, or
  `number` for an open pull request of the same repository, both of your workgroup.
  While an entry has an open target, the answer names it with `existing` true and nothing is captured or changed;
  once it is closed or merged, assign the entry again:
  `{"type": "task.capture", "params": {"repo": "example-org/example-repo", "list": "test-results", "entry": "hub/tasks", "title": "Repair the test run hub/tasks", "text": "Two tests of the queue fail."}}`
