# CHECKPOINT-CONVERSATION – contract changes

Additive.
Owner's decision (a) under E-66/E-67 (task 01a2699c, ADR-111 addendum 2026-12-14): a checkpoint that a newer complete
checkpoint of the same session and the same conversation supersedes archives its row but not its chunks.
Only the conversation ID shows that the newer checkpoint continues the same conversation: after `/clear` or a resume
under a new ID the same platform session exports another conversation file.

## Device API
- `api/device-context-commit.request.json`: new optional `conversation_id`, the `claude_session_id` of the checkpoint's
  `context.json`, unsealed (any UUID version, lower case).
  The hub stores it with a checkpoint only (`context_object.conversation_id`, migration
  `20261214102521_superseded_chunks_kept_out`); without it every chunk of a removed checkpoint is archived, as before.
- `api/device-state.response.json`: section `contexts`, `api` 3: the hub takes `conversation_id` with the commit.
  The runner sends it only to such a hub, so an older hub (which refuses the unknown field `400 request_invalid`) gets
  the request it knows.
  An older runner sends no `conversation_id`: its checkpoints archive their chunks.

## Fixtures
- `api/device-context-commit.request/{valid/conversation.json, invalid/conversation-upper-case.json}`.
