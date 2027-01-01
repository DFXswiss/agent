# ADR-1050: Direct messages between members of an organization

Status: Accepted (2026-12-12; order of the owner).
Behind the feature switch `direct_messages` (ADR-906 §11).
Extends
[ADR-069](069-community-chat.md) (the community's message format is reused for a message between two persons) and the
notifications of [ADR-020](020-notifications-in-app-and-session-pings.md) (a new kind `message.direct`).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-58](../KONZEPT.md#e-58), [E-50](../KONZEPT.md#e-50), [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: A member writes a text message to another member of an organization both belong to; the recipient gets a notification and can reply; only the two persons and their agents can read it.
  Each message is sealed under a fresh message key that the sender wraps to every reader's identity key (the two persons and their active agents in the organization's verified membership log), signed by the sender;
  the hub stores the sealed message with sender, recipient, organization, times and the reply reference, checks the sender from the signed request, the membership and the reader set, and never holds a key.
  Routes `/v1/direct-messages…`, CLI `agent-platform message send|reply|list|read`, MCP tool `send_direct_message`.
  Hub migration `20261212154500_direct_messages`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner wants members to write to each other directly: member A writes to member B of an organization they share, B
sees it as a message with a notification and can reply, and nobody else can read it - not the other members, not the
operator, not the hub.

What exists (checked at the base of this pull request):

- **The community chat** (ADR-069, `14-community.md`, `agent_hub.community`): one room for every user, end-to-end
  encrypted under a community key `CMK_e` that holders wrap to requesters.
  Its message is a signed AEAD object
  (`agent_hub.crypto.signed`): `{header, ct, sig}`, `ct = AES-GCM(k_msg, body, AAD = canonical(header))`, `sig =
  Ed25519_author(P‖"community-sig\0"‖canonical(header)‖ct_raw)`; its body rules (`check_text`) refuse control, bidi and
  zero-width characters.
  A shared room key fits a room of everybody; for two persons it would need a key per pair, a
  request and serve protocol per pair and epochs per pair.
- **Whiteboards** (`04-crypto.md` §4.3): entries are events sealed under the workgroup or org key; every reader of the
  scope reads them.
  A message between two persons cannot use a scope key that the whole workgroup holds.
- **Key wraps** (`04-crypto.md` §4.2): HPKE base mode to a recipient's X25519 key with an `info` that binds the wrap to
  its purpose.
  Every user has an identity with an X25519 `kem` key, and every own-identity agent (ADR-082, ADR-432) its
  own, both in the verified membership log of each organization the person belongs to (`OrgState.principals`,
  `OrgState.agents_of`).
  The hub and every client compute the same state from the same log.
- **Notifications** (`agent_hub.notifications.rules`): a content-free row `hub.notification` (recipient, kind, org,
  `ref`, times), the hub's `detail` and `target` (`agent_hub.notifications.view`), the stream frame `notification` and the
  unread count after the commit (`publish_rows`).
  This ADR adds one kind to its closed list.
- **The feature switch** (ADR-906 §11, `agent_hub.features`): per feature one switch per environment in
  `src/agent_hub/features.json`; a route declares its feature and does not exist while it is off.

## Decision

### 1. One message, one key, a wrap per reader

A message is the community's signed AEAD object with its own labels, sealed under a fresh 32-byte message key `DMK`
that the sender draws for this message alone.
The sender wraps `DMK` to the X25519 identity key of every **reader** and
puts the wraps into the signed header.
The readers of a message in organization O between the persons A (sender) and B
(recipient) are, in the verified membership log of O: A, B, and the active agents of A and of B (`agents_of`).
Nobody
else holds a wrap, so nobody else can open it; the hub holds no key at all.

No pair key, no epochs, no key requests: a new agent of B reads the messages written after it joined; the ones before
stay closed to it (its user's browser reads them).
A removed agent keeps what it read; the next message is not wrapped
to it.

### 2. The hub checks the sender, the membership and the readers

- **Verified sender.**
  The author of the header is the cryptographic actor of the signed request
  (`agent_hub.agents.identity.actor`: the user, or the user's own-identity agent); the sender person is the user it
  acts for.
  Nothing in the body names the sender.
- **Membership.**
  The sender person and the recipient are active user members of the organization in its verified
  log; the recipient is another person.
  A sender who is no member is refused.
- **Readers.**
  The wraps name exactly the readers of §1 in the hub's verified log; any other set is refused with the
  readers the hub expects, so a client whose log is behind reads the log again and seals once more.
- **Signature** under the author's signing key from the verified log.

### 3. What the hub stores and never deletes

One row per message: ID, organization, sender person, author, recipient, reply reference and its thread, the hub's
receive time, the ciphertext size, the sealed header, ciphertext and signature, and the time the recipient read it.
Rows are never deleted or changed, except that the read time is set once (E-66; a trigger refuses everything else).
No route, command or client deletes a message, neither the sender, the recipient nor an admin.
This describes what is built: since the supplement of 2027-01-01 [E-66](../KONZEPT.md#e-66) binds only the software's own deletions and does not forbid a deletion by a person ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)).

### 4. Notification and live delivery

A new message writes one notification row of the new kind `message.direct` to the recipient person (`ref` =
`<sender>:<message>`), in the storing transaction; after the commit the row goes out as the frame `notification` with
the recipient's unread count (`publish_rows`), and the frame `direct_message` goes to the sender's and the recipient's
channels, so every open client of both persons reads the conversation again.
The row is also pushed to the
recipient's installed apps (ADR-456) as the variant `message`, whose sentence the service worker has; the push names
neither the sender nor the text.

### 5. Reading

The hub lists a person's conversations in an organization (newest first, with the hub's unread count per conversation)
and the messages of one conversation (newest first, paged).
Only the two persons of a message - through their
browsers or agents - get it from the hub; a third person, also an admin of the organization, gets nothing.
Listing
needs active membership in the organization.
The client verifies every message before it opens it: the signature
under the author's key from its verified log; the header against the row (`id`, `org`, `author`, `to`, `reply_to`);
the author acting for the row's sender; the reader set (both persons are readers, and every reader is one of the two
persons or an agent of one of them); and, in a conversation it asked for, that the row is a message between itself and
the other person.
A message that fails shows "Message could not be verified", never its content, and is not answered:
a reply takes its organization and its other person from the verified message only.

### 6. Feature switch

Every route of this ADR belongs to the feature `direct_messages` (`src/agent_hub/features.json`).
While it is off the routes do not exist (`404 not_found`, like any unknown path), the agent tool and its MCP tool refuse
before they send anything (`hub_refused`, reason `direct_messages_off`) and the web client offers nothing
(`featureOn(config, "direct_messages")`).
Stored messages and notification rows stay stored and valid.

### 7. Sessions

A platform session works for a task on a device; it holds no identity of a person and cannot sign or open a message
of a person.
The session platform API (`03-api.md` §8) therefore has no tool for direct messages.
A person's agent -
also the main orchestrator inside a platform session, which serves the agent tool as an MCP server (ADR-082 §6.5) -
sends, reads and replies with the agent tool's commands and its MCP tool `send_direct_message`.

## Contract

This section is the contract of the three implementations (hub, agent tool, web).
Where it names an existing element,
that element is reused as it is.

### C1. Feature switch

- `src/agent_hub/features.py`: `DIRECT_MESSAGES = "direct_messages"`, in `FEATURES`.
  No entry in `KIND_FEATURES` (the
  message is no sealed event kind).
- `src/agent_hub/features.json`: the switch `direct_messages`, one line per environment.
- `GET /v1/config` publishes it: `features.direct_messages` (bool).
  In `contracts/api/config.response.json` it is
  optional, because a hub older than the feature does not send it; a client reads its absence as off.
- Every route of C4 declares `feature="direct_messages"`.

### C2. Cryptography (`04-crypto.md` §4.19)

Python reference `agent_hub.crypto.directmessage` (copied to `agent_runner.crypto.directmessage` by the copy tool,
`ORIGIN.json`); the shared vectors are `contracts/vectors/direct-message.json` (generator
`agent_hub.directmessages.vectors`, checked by `tests/platform/hub/directmessages/test_vectors.py`, by
`tests/platform/tool/test_direct_message_vectors.py` for the runner copy and by the web client's vector test).
Every
reader ID in `header.keys` is a UUIDv7; the hub refuses any other key with `header_invalid`.

- Item: Message key `DMK`
  - Definition: 32 random bytes per message, drawn by the sender
- Item: Content key
  - Definition: `k_dm = HKDF(ikm = DMK, salt = header.salt (32 B), info = P‖"direct-message")`
- Item: Wrap of `DMK`
  - Definition: `keys[r] = b64u(enc ‖ ct)`: HPKE base mode (suite of §1) single-shot seal of `DMK` to the X25519 `kem` key of reader `r` (its key in the verified log), `info = P‖"dm-key\0"‖canonical({"id": header.id, "org": header.org, "recipient": r})`, empty AAD
- Item: Header
  - Definition: `{"v":1, "alg":"A256GCM-HKDF", "id":<uuidv7>, "org":<org>, "author":<principal>, "to":<user>, "reply_to":<uuidv7 or "">, "ts":<time>, "keys":{<principal>:<wrap>, …}, "salt":<b64u 32 B>, "nonce":<b64u 12 B>}`; exact key set; `keys` 2–64 entries, each key a UUID, each value a wrap of exactly 80 bytes
- Item: Ciphertext
  - Definition: `ct = b64u(AES-256-GCM(k_dm, nonce = header.nonce, body, AAD = canonical(header)))`, at most 16 KiB decoded
- Item: Signature
  - Definition: `sig = b64u(Ed25519_author(P‖"dm-sig\0"‖canonical(header)‖ct_raw))`; the wraps are part of the signed header
- Item: Body (body JSON)
  - Definition: `{"text": …, "v": 1}`, exact key set; `text` the community's text rule (`14-community.md` §3: 1–2000 code points, no surrounding white space, no control character but line feed and tab, no bidi, zero-width or separator character)

Check order (as `agent_hub.crypto.signed`): object key set, header key set, canonical form, field formats
(`header_invalid`), `ct` encoding, size (`size_exceeded`), signature (`signature_invalid`), then, in a client,
unwrapping (`decrypt_failed`), decryption (`decrypt_failed`) and the body (`header_invalid`).

### C3. Data model and migration (hub series, IDs)

Created with `python scripts/new_migration.py hub direct_messages --purpose "direct messages between members: the
sealed message, who to whom, read time; never deleted"`.
The table `hub.direct_message`:

| Column | Type | Meaning |
|---|---|---|
| `id` | uuid PK | `header.id` |
| `org_id` | uuid | `header.org` |
| `sender_id` | uuid | the sender person (`acting_user` of the author) |
| `author_id` | uuid | the signer: the sender or one of its agents (`header.author`) |
| `recipient_id` | uuid | the recipient person (`header.to`); `CHECK (recipient_id <> sender_id)` |
| `reply_to` | uuid NULL | `header.reply_to`, null for `""` |
| `thread_id` | uuid | the thread: `reply_to`'s thread, else `id` |
| `created_at` | timestamptz | the hub's receive time |
| `ct_bytes` | integer | size of the ciphertext (1–16384) |
| `header` | jsonb | the signed header |
| `ct` | bytea | the ciphertext |
| `sig` | bytea | the signature (64 bytes) |
| `read_at` | timestamptz NULL | when the recipient read it (set once) |

Indexes: `(org_id, recipient_id, sender_id, created_at DESC, id DESC)`, `(org_id, sender_id, recipient_id, created_at
DESC, id DESC)`, `(thread_id)`.
A trigger refuses `DELETE`, `TRUNCATE` and every `UPDATE` but setting `read_at` from
null (E-66).
The writer role gets `SELECT, INSERT, UPDATE`.
`hub.notification.kind` gains `message.direct`.
The table is
in the backup (`agent_hub.backup.tables`) and in the visibility list of ADR-046.
Additive: the previous hub code starts
on this schema.

### C4. Routes (`03-api.md` §4.12a)

Auth `browser` (a signed browser session or the user's agent, KOR-24), right `user`, `feature="direct_messages"`.
Bodies
are closed (`extra="forbid"`, strict types).

**`POST /v1/direct-messages`** - send or reply.

Request: `{"message": {"header": {…}, "ct": "…", "sig": "…"}}`.

Checks, in this order (the first that fails answers):

1. Body out of form: `400 request_invalid` - also a message object with another key set than `header`, `ct` and
   `sig`, a `ct` that is no base64url of at least 16 bytes (the AES-GCM tag) or a `sig` that is no base64url of 64
   bytes (`common.json#/$defs/direct_message`), each with the pointer of the field, checked before a stored message is
   looked at (step 4); `ct` longer than the 16 KiB bound: `413 size_exceeded`.
2. Header (C2): `400 header_invalid`.
3. `header.author` is not the request's actor: `403 forbidden`.
4. Idempotency by `header.id`: a message stored under that ID with the same bytes (header, `ct`, `sig`) answers `200`
   with `replayed: true` and nothing of the steps below is checked again (a retry after a change of the members still
   finds its message); other bytes under a stored ID `409 id_conflict`.
5. The organization `header.org` does not exist: `404 not_found`.
6. The sender person is no active user member of the org: `403 forbidden`.
7. `header.to` is the sender person: `400 request_invalid` (pointer `/message/header/to`); no active user member of the
   org: `404 not_found`.
8. `header.reply_to` names no stored message of the org between the same two persons: `400 request_invalid` (pointer
   `/message/header/reply_to`).
9. The key set of `header.keys` is not the reader set of §1 in the hub's verified log: `409 conflict` with
   `detail: {"reason": "readers_changed", "readers": [<principal>, …]}` (sorted).
10. Signature under the author's key from the verified log: `401 signature_invalid`.
11. Rate limit of the sender person (burst 20, one more every 3 s; the community's `PostLimiter`): `429 rate_limited`
    with `Retry-After`.
    A concurrent send of the same ID that commits first makes this one a repeat or an
    `id_conflict` as in step 4.
    The token is taken once the row is inserted, in the same transaction, so a repeat -
    found in step 4 or by the insert - takes none, and a refusal for the rate rolls the inserted row, its audit row and
    its notification row back.

Effects (one transaction): the row (C3); the audit row `direct_message.send` (actor the sender person, `org_id`,
target `direct_message` = the ID, detail `{ct_bytes, reply}`); the notification row `message.direct` to the recipient
(`org_id` = the org, `ref` = `<sender>:<id>`).
After the commit: `publish_rows` of the notification and the frame
`direct_message` `{org, id, with}` to the sender's and the recipient's channels (`with` = the other person of each).

Response `200`:

```json
{"id": "01a26b00-0000-7000-8000-000000000001", "org": "01a20964-0000-7000-8000-000000000000",
 "thread": "01a26b00-0000-7000-8000-000000000001", "created_at": "2026-12-12T15:30:00.123Z", "replayed": false}
```

**`GET /v1/direct-messages/conversations?org=<org>&before=<user>&limit=<n>`** - one page of the caller's conversations
in the org, newest first (by the newest message, then the other person's ID descending), `limit` 1–100 (default 50);
`before` the other person of a conversation of the caller (`400 request_invalid` otherwise): the page starts after that
conversation.

```json
{"org": "…", "unread": 3, "total": 140, "complete": false, "next_before": "<user or null>",
 "conversations": [{"with": "<user>", "last_id": "<message>", "last_at": "<time>", "unread": 2, "messages": 14}]}
```

`unread` (per conversation and in total) counts the messages to the caller without `read_at`; `total` is the number of
all the caller's conversations in the org, which the hub counts in the database at every answer, independent of the
page and `limit`; `next_before` is the `with` of the last conversation of the page when more follow (the `before` of the
next page), else null, and `complete` is true exactly when `next_before` is null.
The caller must be an active admin or
member of the org, as the hub's rights API checks `org:member` (`agent_hub.orgs.rights.require`; a device is none);
otherwise `404 not_found`, as for every read (03-api.md section 1).
The same holds for `GET /v1/direct-messages`.

**`GET /v1/direct-messages?org=<org>&with=<user>&before=<message>&limit=<n>`** - one conversation, newest first,
`limit` 1–100 (default 50); `before` a message ID of the conversation (`400 request_invalid` otherwise).

```json
{"org": "…", "with": "<user>", "total": 14, "unread": 2, "next_before": "<message or null>",
 "messages": [{"id": "…", "org": "…", "from": "<sender person>", "author": "<principal>", "to": "<user>",
               "reply_to": null, "thread": "…", "created_at": "<time>", "read_at": null,
               "message": {"header": {…}, "ct": "…", "sig": "…"}}]}
```

`total` is the number of messages of the whole conversation, which the hub counts in the database at every answer; it
does not depend on the page, `limit` or the bound of the conversation list (a client shows "Show all {n}" from it).
`unread` counts the messages of the conversation to the caller without `read_at`.

**`GET /v1/direct-messages/{id}`** - one message: `{"message": <row as above>}`; `404 not_found` unless the caller's
person is its sender or its recipient and an active admin or member of its org (`org:member`).

**`PUT /v1/direct-messages/read`** - `{"org": "…", "with": "<user>", "until": "<message>"}` → `{"org", "with",
"unread", "marked"}`: sets `read_at` on every unread message from `with` to the caller up to and including `until` (a
message of that conversation sent to the caller, else `400 request_invalid`); `marked` the number of rows set; idempotent.
The caller must hold `org:member` in the org, a write of the rights API: `403 forbidden` on a known org, `404 not_found`
on an unknown one.

Errors: `400 request_invalid`, `400 header_invalid`, `401 signature_invalid`, `403 forbidden`, `404 not_found`, `409
conflict` (`readers_changed`), `409 id_conflict`, `413 size_exceeded`, `429 rate_limited`.
No new error code.

Read actions: `direct_messages.conversations`, `direct_messages.list`, `direct_messages.message`.

### C5. Notification `message.direct`

- `hub.notification.kind` and `notification_kind` of `contracts/api/objects.json` gain `message.direct`.
- `detail`: `{"from": <user>, "message": <id>}` from `ref` `<sender>:<id>` (null for another form).
- `target`: `{"kind": "messages", "org": <org>, "with": <sender>}`.
- Push (`agent_hub.push.sender.VARIANTS`): `message.direct` → variant `message`, `url` `/notifications`, `tag`
  `message.direct:<notification>`, urgency normal; the payload is the content-free one of every pushed kind (`v`,
  `kind`, `variant`, `url`, `tag`, `notification_id`, `lang`, `unread`) and carries neither the row's `ref` (the
  sender's ID) nor any text; `web/public/sw.js` turns the variant into a fixed sentence.

### C6. Live frame

`direct_message` `{org, id, with}` (`03-api.md` §5) to the user channel of each of the two persons (their agents
receive on it, ADR-082); content-free.
A client reads the conversation again on it.

### C7. Agent tool (`11-agent-access.md` §8)

Module `src/agent_platform/messages.py`.
Every command reads `features.direct_messages` of `GET /v1/config` first and
ends `hub_refused`, reason `direct_messages_off`, while it is not true.

- `agent-platform message send --org <org> --to <user> --text <text|->`: verifies the org's log, computes the readers
  (§1) from it, seals (C2) and sends.
  On `409 conflict` `readers_changed` it reads the log once more and seals again
  once.
- `agent-platform message reply --message <id> --text <text|->`: reads the message (`GET /v1/direct-messages/{id}`),
  verifies it as `list` does (§5) and answers its other person in its org - both from the verified message - with
  `reply_to` = the message; a message that does not verify is refused (`hub_refused`, reason `message_unverified`,
  `verified: false`) and nothing is sent.
- `agent-platform message list --org <org> [--with <user>] [--before <id>]`: without `--with` one page of the
  conversations with `total` and `next_before` (`--before` the other person named by `next_before`), with it one page
  of the messages (`--before` the message named by `next_before`), each verified (§5) and opened (`text`, or
  `verified: false` and no text).
- `agent-platform message read --org <org> --with <user> --until <message>`: marks as read.

MCP: the agent tool's server (`agent_platform.connector`) gets the tool `send_direct_message` with the arguments
`{org, to, text}` (runs `message send`) or `{reply_to, text}` (runs `message reply`); any other set of arguments is
`invalid_argument`.
Every other command stays reachable through `run`.

### C8. Web

The web client is part of this ADR's pull request and builds on C1-C6: the switch from `GET /v1/config`, the routes
and frames as above, the crypto of C2 with its vectors, the verification of §5 and the notification target `messages`.

### C9. What the hub sees (`04-crypto.md` §7)

Message IDs, organization, sender person, author, recipient, reply reference and thread, receive and read times,
ciphertext sizes, the reader IDs of each message (the keys of `header.keys`) and the sender's clock time (`header.ts`).
Not visible: the text, `DMK`.

## Rejected alternatives

- **A pair key per two persons** (the community's model per pair): epochs, requests and serving per pair, and a new
  agent would need a person online to get the key.
  A key per message needs none of it.
- **The workgroup or org key**: every member of the scope could read the message.
- **The hub derives readers and the client trusts it**: the client computes the readers from its own verified log; the
  hub only refuses a set that does not match its log, so a hub cannot add a reader.
- **Deleting messages**, also as a tombstone that erases the ciphertext and keeps the row: not built; a stored message stays as it was sent.
  It was rejected under the reading of E-66 before 2027-01-01; the rule no longer stands against a deletion that a person triggers.
- **A session tool**: a session holds no identity of a person (§7).

## Consequences

- Two members of an organization write to each other end-to-end encrypted; the hub stores and counts, but cannot read.
- A message stays readable for exactly the readers it was sealed for.
- Behind the switch `direct_messages`.
