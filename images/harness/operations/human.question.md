<!-- when: to ask the person of the task what only a person can answer -->
- `human.question` – ask the person responsible for this task a question only a person can answer, for one of the four
  reasons of section "Work your task through to the end" (main session only; up to 4000 characters, list the options
  when there are some; `reason` is `sign_in`, `missing_access`, `reserved_approval` or `order_conflict`, and where the
  platform checks this a question without it is refused with `question_needs_reason`):
  `{"type": "human.question", "params": {"question": "The connected GitHub account may only read example-org/example-repo, and the task needs a branch there.\n- grant the account write access\n- name another repository", "reason": "missing_access"}}`
