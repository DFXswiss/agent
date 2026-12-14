# COMMUNITY-READER – the hub counts the unread messages and names the actions of a message

Additive contract changes (ADR-027 section 3).
The unread count of the community and what a reader may do on a
message are computed once, by the hub (KONZEPT rule E-58, owner's decision of 2026-12-04); the web client and the agent
tool show the hub's values and compute neither.

- The reader's figures `unread`, `head_seq`, `last_read_seq` and `posted` (`agent_hub.community.store.reader`, the same
  figures as in `GET /v1/community`) are required in the answers of `GET /v1/community/messages`
  (`api/community-messages-list.response.json`), `PUT /v1/community/read` (`api/community-read-put.response.json`) and
  `DELETE /v1/community/messages/{id}` (`api/community-messages-delete.response.json`, after the deletion).
- `actions` is required on every row of `GET /v1/community/messages` (`api/objects.json#/$defs/community_message_row`):
  `delete` on the reader's own message - exactly where `DELETE /v1/community/messages/{id}` grants the author role:
  the author acts for the reader's user, so an own-identity agent and its user each have it on the other's messages
  (ADR-082) -, `remove` for a moderator, `mute` for a moderator unless the author is a
  moderator; empty on a removed message (`agent_hub.community.store.actions`).
- The live frame `community {change, seq}` stays one frame to every browser: a reader takes its figures from the pull
  that every `message` and `delete` frame starts (14-community.md section 5).

Clients of before this change ignore the added fields; their own count stays as it was.
The old answer forms
(`{"last_read_seq"}` alone, `{"deleted"}` alone, a row without `actions`) are refused by the contracts
(`fixtures/api/*/invalid/old-form-*.json`).
