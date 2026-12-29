# ADR-371: the organization that serves a hosted orchestrator without an access

Additive.

- `api/objects.json`: `task_row` gets the optional `serving_org_id` (UUID).
  It is present only for a hosted orchestrator (ADR-320) whose task is `failed` with `model_access_unavailable` or `combination_unavailable` while an organization of its owner serves it, for either agent program.
  It names that organization as the last access decision of the task's main session found it.
  A login of one of its subscriptions continues the task; the owner's own access does not.
  An older hub leaves it out, and a client then asks for the owner's own access as before.
