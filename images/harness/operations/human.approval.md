<!-- when: to ask the person of the task for an approval the rules reserve for a person -->
- `human.approval` – ask the person for an approval the rules reserve for a person before you go on (main session
  only; `reason` as for `human.question`, as a rule `reserved_approval`):
  `{"type": "human.approval", "params": {"question": "May I delete the branch old-release in example-org/example-repo?", "reason": "reserved_approval"}}`
