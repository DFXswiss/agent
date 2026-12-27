<!-- when: to reach another person of the organization -->
- `person.request` – reach another person of the organization (not the task owner, whom `human.question` asks; main
  session only): the platform captures a task for that person (`person`: their user ID from `list_members`), tells them
  at once and they answer on that task's whiteboard or complete it.
  `text` holds the question, the context and what you
  need back (up to 4000 characters), `urgency` is optional, `reason` as for `human.question`; the result names the task
  (`task_id`):
  `{"type": "person.request", "params": {"person": "0193002d-0000-7000-8000-000000000043", "title": "Release window for the payment fix", "text": "The release of the payment fix to production needs your window: Tuesday or Thursday morning?", "reason": "reserved_approval"}}`
