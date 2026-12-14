# HOT-41 – contract changes

ADR-027 section 3 (breaking for one detail key, coordinated hub and runner release).

- `audit/session.continued.json` and its outbox body in `outbox/objects.json`: the detail key `prompt_id` is renamed
  to `continuation_id` (the ID of the continuation prompt, unchanged value).
  The old key named a prompt and so broke
  the plaintext guard of audit detail keys (`agent_hub.audit.chain`), which refuses every key with a word such as
  `prompt`, `text` or `name` even when its value is an ID.
- A hub of this change that still receives the old key refuses only that item (`request_invalid`, `outbox.rejected`);
  the outbox sequence continues.
  An older hub refuses the new key the same way.
  A content refusal of any single
  outbox item never fails the whole push.
- Fixtures: the `session.continued` fixtures carry `continuation_id`; new
  `outbox/audit/invalid/session-continued-prompt-id.json` (the old key).
- No contract change, a hub fix found by the new check: the hub's outbox model lacked the listed action
  `runner.operator_github_users` (KOR-47) and refused each such item; it now stores them.
- Every detail schema of `enums/outbox-audit-actions.json` and every detail the runner writes is checked against the
  hub's audit row check, including the plaintext guard (`tests/platform/contracts/test_outbox_audit_rows.py`).
