<!-- when: to add a pull request of the task to a milestone -->
- `milestone.link_pr` – add a pull request of your own task to a milestone; the pull request must be linked to your
  task (a pull request your session created is; otherwise `params_invalid` with the reason `pr_not_linked`):
  `{"type": "milestone.link_pr", "params": {"milestone_id": "0193002d-0000-7000-8000-0000000000d1", "repo": "example-org/example-repo", "number": 42}}`
