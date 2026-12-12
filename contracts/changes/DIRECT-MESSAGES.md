# DIRECT-MESSAGES – direct messages between members of an organization

Additive changes (ADR-027 section 3). ADR-1050, 03-api.md section 4.12a, 04-crypto.md section 4.19, 02-data-model.md
section 2.6.

- `api/direct-messages-{post,conversations,list,get,read-put}.{request,response}.json` and their rows in
  `api/INDEX.json` (auth `browser`, right `user`, section 4.12a; behind the feature `direct_messages`): send or reply
  (`{message}` → `{id, org, thread, created_at, replayed}`), the conversations of the caller in an organization, one
  conversation newest first, one message by its ID, and the read mark of a conversation.
- `common.json`: `$defs/direct_message`, `$defs/direct_message_header`, `$defs/direct_message_wrap`; the error detail
  `readers` (the readers the hub expects) and the reason `readers_changed` of `409 conflict`.
- `api/objects.json`: `$defs/direct_message_row`; the notification kind `message.direct` with its `ref`
  (`<sender>:<message>`), its `detail` `{from, message}` and the target kind `messages` with `with`.
- `api/config.response.json`: optional `features.direct_messages` (on in `dev` and `local`, off in `stg` and `prd`);
  the hub always sends it, a hub older than the feature does not (a client reads its absence as off).
- `ws/INDEX.json`, `ws/sse/direct_message.json`, `ws/sse/objects.json`: the frame `direct_message` `{org, id, with}`.
- `audit/direct_message.send.json` (`{ct_bytes, reply}`), `audit/read.direct_messages.{conversations,list,message}.json`,
  `enums/audit-actions.json` (group `message`; the reads in group `read`).
- No new error code.
- Fixtures: `fixtures/api/direct-messages-*/{valid,invalid}/…`, `fixtures/audit/direct_message.send`,
  `fixtures/audit/read.direct_messages.*`, `fixtures/ws/sse/direct_message`, `fixtures/ws/sse/frame/valid/direct-message.json`.

Rollout: the hub migration `20261212154500_direct_messages`, then the hub (feature on in `dev`, `local`), then the agent
tool (`agent-platform message …`) and the web. An older hub answers every route `404`; an older client lists a
`message.direct` notification with the target kind it does not know.
