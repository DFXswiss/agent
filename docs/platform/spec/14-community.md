# 12 Community: one group chat of all users

Status: binding (KOR-26, ADR-069).
Extends `02-data-model.md` (§2 here), `03-api.md` (§4, §5 here), `04-crypto.md`
(§3 here) and `06-web.md` (§6 here).
Where this file and the others disagree on the community, this file wins.

## 1. Scope

- One room, **Community**, for every signed-in user of the platform, independent of the organization in view.
- Read and write for every user with an account; live delivery; sender name and exact time; history with loading of
  older messages; unread count in the navigation; Enter sends, Shift+Enter breaks the line; links clickable, no HTML,
  nothing loaded from elsewhere (the CSP of `03-api.md` §1 is unchanged); usable on a phone.
- Order: limits per user; authors delete their own messages; moderators remove any message and mute users.
  An
  own-identity agent (ADR-082) shares its user's limits, and a mute binds the person: a mute of its user binds it as
  well (it neither posts nor serves key requests), a mute named through the agent binds its user and every agent of
  the user, and an unmute through any of them frees them all.
  A moderator is never muted: a user granted the role
  while a mute of it or of its agent is stored is free.
- Not in this version: files and images, several rooms, reactions, mentions with notifications, KI-session access
  (ADR-069 §9), key rotation (ADR-069 §10).
  Messages between two members of an organization are not part of the
  community: they are the direct messages of [ADR-1050](../adr/1050-direct-messages.md) (`03-api.md` §4.12a), which
  reuse the community's message format with a key per message instead of the community key.

## 2. Data model (hub, migration `0018_community`)

### 2.1 Tables

`→ principal` names the meaning of a user column; like `audit`, the community tables carry **no** foreign keys (the
community is hub-wide and every org export carries it completely, `decisions/KOR-26.md` 5).
In the split form of a backup the hub-wide file carries it once.

- Table: `community_epoch`
  - Columns: `epoch` int PK (≥ 1), `key_check` bytea(32), `created_by` uuid → principal, `created_at`
  - Notes: one row per community key epoch; v1 creates only epoch 1
- Table: `community_wrap`
  - Columns: (`epoch` → community_epoch, `user_id` → principal) PK, `wrap` bytea, `sig` bytea(64), `created_at`
  - Notes: the user's self-wrap of `CMK_e` (signed by the user)
- Table: `community_request`
  - Columns: `user_id` uuid PK → principal, `id` uuid UNIQUE, `kem_pub` bytea(32), `sig` bytea(64), `created_at`, `offered_at` NULL, `epoch` NULL, `wrap` NULL, `wrapped_by` uuid NULL, `wrap_sig` bytea(64) NULL, `wrapped_at` NULL
  - Notes: one open key request per user with its one-off X25519 key; the wrap fields are set together by the first holder
- Table: `community_reject`
  - Columns: (`wrapper_id`, `user_id`) PK → principal, `rejected_at`
  - Notes: a user rejected a wrong key of that wrapper
- Table: `community_member`
  - Columns: `user_id` uuid PK → principal, `joined_at`, `last_read_seq` bigint ≥ 0 (default 0), `muted_at` NULL, `muted_by` uuid NULL
  - Notes: created by `join`, one row per ID that joined (the user, or an own-identity agent); the read position of a person is the furthest one of the rows of the user and the user's agents with full access (§4.1)
- Table: `community_moderator`
  - Columns: `user_id` uuid PK → principal, `granted_at`
  - Notes: maintained by the operator CLI only
- Table: `community_message`
  - Columns: `seq` bigint PK (gapless, ascending), `id` uuid UNIQUE, `author_id` uuid → principal, `epoch` int, `created_at`, `ct_bytes` int, `header` jsonb NULL, `ct` bytea NULL, `sig` bytea(64) NULL, `deleted_at` NULL, `deleted_as` text NULL (`author`|`moderator`), `deleted_by` uuid NULL
  - Notes: `header`/`ct`/`sig` are NULL exactly when `deleted_at` is set (tombstone)
- Table: `community_reader` ([KONZEPT E-101](../KONZEPT.md#e-101), ADR-4749, hub migration `20270101140428_community_reader`)
  - Columns: `reader_id` uuid PK, `joined` boolean, `posted` boolean, `last_read_seq` bigint ≥ 0, `unread` bigint ≥ 0
  - Notes: the reader's figures of §4.1, one row per reader: a person under the user's ID, or the agent of a session under its own (`hub.community_person` names the reader of an ID).
    The row of the nil UUID holds the figures of everybody who neither joined nor posted: its `unread` is the number of messages that are not removed.
    Triggers of `community_member` and `community_message` write the rows in the transaction of a join, a moved read position, a message and a removal, for every writer (enabled always, so also in a restore).
    What moves many readers runs one after the other under the advisory lock of the `seq`; a moved position locks the reader's row alone.
    History class `3c`, not exported: a restore's triggers fill it.

Every table but the derived `community_reader` is in the backup (`agent_hub.backup.tables`), and every one is in the column map of ADR-046.

### 2.2 Lifecycle

- `join` inserts the member row (idempotent).
  A request is replaced by a new one of the same user and removed when
  the user stores the self-wrap.
  A deleted message keeps its row as a tombstone; nothing is purged in v1.
- Rule [E-66](../KONZEPT.md#e-66) (the hub does not delete, 2026-12-08): a replaced or removed request (without its
  `wrap` and `wrap_sig`, which the hub sets to NULL and never keeps), a mute and its unmute (`muted_at`, `muted_by`)
  and a removed moderator are kept in `hub.row_history` with selection kind `hub` (`02-data-model.md` §2.10), so every
  export carries them; `community_epoch`, `community_wrap` and `community_reject` are never deleted or changed.
  The
  erasure of the header, ciphertext and signature of a deleted message ([ADR-069](../adr/069-community-chat.md) §5) is
  a recorded exception until the owner decides ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)); the message
  row with author, times and who deleted it stays.
- Rollback of the hub to a release before the community: the migration is forward-only like every hub migration;
  the runbook step is `DROP TABLE hub.community_message, hub.community_request, hub.community_reject,
  hub.community_wrap, hub.community_member, hub.community_moderator, hub.community_epoch; DELETE FROM
  hub.schema_version WHERE version = 18;` (as the owner role) after a backup.
  `hub.community_reader` stays: without the two tables nothing writes or reads it.

### 2.3 What the hub sees (addition to `04-crypto.md` §7)

- Data: community message IDs, author IDs, sequence numbers, receive times, sender times (`header.ts`), ciphertext sizes, epoch, tombstone facts
  - Purpose: ordering, paging, deletion, limits, audit
- Data: key epochs and key checks, who holds a self-wrap, open key requests (user, request ID, one-off public key, lease and wrap times, wrapper), rejections
  - Purpose: key distribution
- Data: members (user ID, join time, read position, whether they posted), mutes, moderators
  - Purpose: unread count, the actions of a message, order

Not visible: message text, display names, the community key.

## 3. Cryptography

- Item: Community key `CMK_e`
  - Definition: 32 random bytes, epoch `e`; created by the first client (§4.2)
- Item: Key check
  - Definition: `key_check = HMAC-SHA256(CMK_e, P‖"community-check\0"‖canonical({"epoch":e}))` (32 B)
- Item: Wrap
  - Definition: `04-crypto.md` §4.2 with `scope = "community"`, `scope_id = "00000000-0000-0000-0000-000000000000"`; `recipient` = the user ID (self-wrap) or the request ID (request wrap); signed by the wrapper's identity over `P‖"wrap\0"‖canonical({epoch,recipient,scope,scope_id,wrap})`
- Item: Key request
  - Definition: `{id, kem_pub}` with a fresh X25519 key; `sig = Ed25519_user(P‖"community-request\0"‖canonical({"id":id,"kem_pub":kem_pub,"user":user}))`
- Item: Message key
  - Definition: `k_msg = HKDF(ikm=CMK_e, salt=header.salt (32 B), info=P‖"community")`
- Item: Message
  - Definition: `{"header":{"v":1,"alg":"A256GCM-HKDF","id":uuid,"author":user,"epoch":e,"ts":time,"salt":b64u32,"nonce":b64u12},"ct":b64u(AES-GCM(k_msg, body, AAD=canonical(header))),"sig":b64u(Ed25519_author(P‖"community-sig\0"‖canonical(header)‖ct_raw))}`; exact key sets; `ct` ≤ 16 KiB decoded
- Item: Body (body JSON, `04-crypto.md` §1)
  - Definition: `{"name":…,"text":…,"v":1}`, exact key set.
    `name`: 1–64 code points, NFC, no surrounding white space, no characters of the Unicode categories Cc, Cf, Zl, Zp.
    `text`: 1–2000 code points, no surrounding white space, no Cc except line feed and tab, none of U+202A–U+202E, U+2066–U+2069, U+200B–U+200F, U+2028, U+2029, U+FEFF

Rules: C1 a user may store a self-wrap only for itself, when creating the epoch or after opening a request wrap; C2
a holder of the current epoch may wrap it for any open, not yet wrapped request whose user has not rejected this
wrapper, unless the wrapper is muted; the hub checks C1, C2 and every identity signature.
The requester
checks the wrapper's signature (key served with the wrap), opens the wrap and compares the key check; on any failure
it rejects.
Readers verify every message signature under the author's identity key (served with the page and pinned
by the reader on first sight: a changed key is shown as "could not be verified") and check the body rules; a message
that fails any check shows "Message could not be verified", never its content.
Vectors:
`contracts/community/vectors.json`.

## 4. API (signed requests of a browser session or, with KOR-24, of the user's agent; right `user` unless stated)

### 4.1 Endpoints

- Method and path: `GET /v1/community`
  - Right: `user`
  - Request → response: → `{epoch, wrap, request, member, moderator, unread, head_seq, limits}`: `epoch` `{epoch, key_check}` of the current epoch or `null`; `wrap` my self-wrap `{epoch, wrap, sig}` or `null`; `request` my open request `{id, wrapped}` with `wrapped` = `{epoch, wrap, sig, wrapped_by, wrapper_sig}` or `null`, or `null` without request;
    `member` `{joined, muted, posted, last_read_seq}`; `moderator` the caller's role (for an own-identity agent: its user's); `unread` messages of others after `last_read_seq` that are not deleted; `head_seq` the newest `seq` or 0; `limits {text_chars, name_chars, burst, refill_seconds}`.
    `unread`, `head_seq`, `last_read_seq` and `posted` are the *reader's figures*, which the hub also serves with the messages, the read position and a deletion.
    They lie stored in `community_reader` (§2.1) and move with the change itself; an answer reads one row by its key and counts nothing.
    The reader is the person (ADR-4749): the user and each of the user's agents with full access (connected by the user, or the hosted orchestrator) share `joined`, the read position and the reader's figures, and a message of one of them is unread for none of them.
    `wrap` and `request` stay the caller's own, because an own-identity agent has its own key.
    The agent of a session reads alone: its membership, position and figures are its own, and its messages are unread for its person
- Method and path: `POST /v1/community/join`
  - Right: `user`
  - Request → response: `{}` → `{joined:true}`; idempotent; the right *member* below holds for the person once the user or one of the user's agents with full access joined
- Method and path: `POST /v1/community/epochs`
  - Right: member
  - Request → response: `{epoch:1, key_check, wrap, sig}` (self-wrap) → `{epoch}`; only while no epoch exists (`409 community_epoch_exists`)
- Method and path: `PUT /v1/community/request`
  - Right: member without self-wrap of the current epoch
  - Request → response: `{id, kem_pub, sig}` → `{id}`; replaces the user's open request; same body again → same answer; per user 3 requests, then one every 20 s (`429 rate_limited`, `Retry-After`)
- Method and path: `GET /v1/community/requests`
  - Right: holder of the current epoch
  - Request → response: `?limit=` (≤ 100, default 20) → `{requests:[{id, kem_pub}]}`: open, unwrapped requests not leased in the last 30 s, never the caller's own or of users who rejected the caller; each returned request is leased to the caller for 30 s
- Method and path: `POST /v1/community/requests/wraps`
  - Right: holder
  - Request → response: `{wraps:[{request, epoch, wrap, sig}]}` (≤ 100) → `{stored, skipped}`; a request that is gone, already wrapped or rejected the caller is skipped; publishes `community {change:"key"}` to each requester
- Method and path: `POST /v1/community/request/reject`
  - Right: `user` with a wrapped request
  - Request → response: `{}` → `{rejected:true}`; clears the wrap, records the wrapper
- Method and path: `POST /v1/community/wraps`
  - Right: member
  - Request → response: `{epoch, wrap, sig}` (self-wrap of the current epoch, `recipient` = caller) → `{epoch}`; only after a holder wrapped the epoch for the caller's request (rule C1, else `403 forbidden`); removes the caller's request; idempotent once stored
- Method and path: `GET /v1/community/messages`
  - Right: `user`
  - Request → response: `?before=<seq>` (newest first, page) or `?after=<seq>` (ascending, catch-up), `limit` ≤ 100 (default 50) → `{messages:[row], authors:{user:{sig_pub, moderator}}, next_before, unread, head_seq, last_read_seq, posted}` (for an own-identity agent `moderator` is its user's role; `unread`, `head_seq`, `last_read_seq` and `posted` are the reader's figures);
    `row = {seq, id, author, created_at, deleted: null | "author" | "moderator", message: {header,ct,sig} | null, actions}`; `actions` what the reader may do, exactly as the routes grant it: `["delete"]` on its own message (the author acts for the reader's user:
    an own-identity agent and its user each have it on the other's messages, ADR-082), as a moderator `["remove","mute"]` (`["remove"]` when the author is a moderator or a moderator's agent), `[]` otherwise and on a removed message
- Method and path: `POST /v1/community/messages`
  - Right: holder, member, not muted
  - Request → response: `{message}` → `{seq, replayed?}`; idempotent by `header.id` (same bytes → `replayed:true`; other bytes or a deleted ID → `409 id_conflict`)
- Method and path: `DELETE /v1/community/messages/{id}`
  - Right: author, or `community:moderator`
  - Request → response: → `{deleted:"author"|"moderator", unread, head_seq, last_read_seq, posted}` (the reader's figures after the deletion); an already deleted message answers the same (idempotent)
- Method and path: `PUT /v1/community/read`
  - Right: member
  - Request → response: `{seq}` → `{unread, head_seq, last_read_seq, posted}` (the reader's figures after the move); the position never moves back nor beyond the newest message; a move by the person or by an agent of the person with full access publishes `community {change:"read"}` to the person
- Method and path: `GET /v1/community/mutes`
  - Right: `community:moderator`
  - Request → response: → `{mutes:[{user, muted_at}]}`: the stored mutes that bind; `user` is the ID the mute is stored on: the ID it was named through, or the person's member row with the lowest ID when that ID did not join; a stored mute of a moderator's person is left out while the role lasts; once the role is revoked it binds and is listed again.
    Newest first, at most 1,000 (`truncated: true` when more bind); with `?before=&limit=1..200` one page (03-api.md §1, Pagination) with `next_before` and `total`, the number of mutes that bind counted up to 1,001 (1,001: more than 1,000)
- Method and path: `PUT /v1/community/mutes/{user}`
  - Right: `community:moderator`
  - Request → response: `{}` → `{muted:true}`; the person must be a member (the user or one of its agents joined, else `404 not_found`) and no moderator (for an own-identity agent: its user no moderator); it mutes the person (§1); named through an ID that did not join, it is stored on the person's member row with the lowest ID
- Method and path: `DELETE /v1/community/mutes/{user}`
  - Right: `community:moderator`
  - Request → response: → `{muted:false}`; frees the user and every agent of the user (§1), named through any ID of the person
- Method and path: `GET /v1/community/moderators`
  - Right: `root`
  - Request → response: → `{moderators:[{user, granted_at}]}`
- Method and path: `POST /v1/community/moderators`
  - Right: `root`
  - Request → response: `{user, granted: bool}` → `{user, moderator}`; the user must exist

Error codes (new, `03-api.md` §11): `community_muted` (403), `community_epoch_exists` (409), `community_no_key` (409:
no epoch, or the caller holds no self-wrap of it), `community_not_member` (409).
Existing: `rate_limited` (429,
`Retry-After`), `size_exceeded` (413), `header_invalid` (400), `signature_invalid` (401), `epoch_stale` (400),
`id_conflict` (409), `request_invalid`, `forbidden`, `not_found`.

### 4.2 Flows

1. **Start of a client** (browser after unlock, or an agent): `POST /v1/community/join`, `GET /v1/community`.
   No epoch → draw `CMK_1`, compute the key check, self-wrap, `POST /v1/community/epochs` (on
   `community_epoch_exists` read again).
   A self-wrap → unwrap, compare with the key check, keep `CMK_e` in memory.
   Neither → draw a one-off X25519 key (memory only), `PUT /v1/community/request`, wait for the frame `key` (or read
   again every minute); a wrapped request → check the wrapper signature, open, compare with the key check, store the
   self-wrap (`POST /v1/community/wraps`), else `POST /v1/community/request/reject`.
   A client that restarted without
   its one-off key makes a new request.
2. **Serve requests** (holders): `GET /v1/community/requests`, seal `CMK_e` to each `kem_pub` with `recipient` = the
   request ID, sign, `POST /v1/community/requests/wraps`; an entry that cannot be sealed is skipped.
   Triggers: start,
   the frame `community {change:"request"}` after a random delay of 0–3 s, every 10 minutes.
3. **Read**: `GET /v1/community/messages?before=` page by page; verify and decrypt; on `community {change:"message"}`
   pull `?after=<newest seq>`; on `community {change:"delete", seq}` drop the plaintext of that `seq` at once and pull
   the same way.
   The browser reads and pulls messages only while the community screen is open; its list page of the muted users, which shows names from them, is a part of the screen (§6).
   Behind every other page it reads `GET /v1/community` on these frames instead, which carries the reader's figures, because a page asks the hub for no messages it does not show (ADR-796).
   The menu of a message offers exactly the row's `actions`; when `GET /v1/community` shows a changed
   `moderator`, the client reads its loaded messages again (`?after=` from the oldest one), so every row carries the
   hub's actions for the new role; a reading that fails is repeated at the next read of `GET /v1/community`.
4. **Post**: build the body, seal under `CMK_e`, `POST /v1/community/messages`; on `429` show the wait time.
5. **Unread**: the hub counts.
   The client shows the `unread` of the reader's figures it received last (from
   `GET /v1/community`, a page of messages, `PUT /v1/community/read` or a deletion) and counts nothing itself; figures
   with a smaller `last_read_seq` or `head_seq` than the ones it holds are older and are ignored.
   While the community
   screen is visible the client sets the read position to the newest `seq` it shows.
   The first-post notice of the
   composer (§6) follows `posted` alone.

### 4.3 Hub checks for `POST /v1/community/messages` (in this order)

Body schema (`request_invalid`) → member (`community_not_member`) → not muted (`community_muted`) → rate limit
(`rate_limited`) → holder of the current epoch (`community_no_key`) → message key sets and formats
(`header_invalid`), `header.author` = caller (`forbidden`), `ct` size (`size_exceeded`), epoch = current
(`epoch_stale`) → signature under the caller's identity (`signature_invalid`) → store (idempotency by `id`).
Every
attempt after the mute check that is not an identical repeat takes a token of the rate limit, refused ones included.

### 4.4 Rights

New right `community:moderator` (`03-api.md` §3): the caller is in `community_moderator`.

## 5. Live channel

New audience `all`: every open `GET /v1/stream` of every user, whichever `org` it follows.
Frame (`03-api.md` §5):

- Frame: `community`
  - Data: `{change, seq}`: `message` (`seq` of the new message, to all; the readers' figures and the actions come with the pull it starts), `delete` (`seq` of the removed message, to all; likewise), `request` (newest `seq`, to all; at most one per 5 s per hub process;
    repeated when a requester with an open, unwrapped and unleased request reads `GET /v1/community` after that window, so a request made inside the window waits at most for the requester's next one-minute read), `key` (to the requester), `mute` (to the user the muted or unmuted principal acts for; its agents receive on that channel, ADR-082);
    `read` (newest `seq`, to the person whose read position moved, whoever of the person and the person's agents with full access moved it: every open page reads `GET /v1/community` again)

## 6. Web (`06-web.md` additions)

- Route `/community` (no org in the path), navigation entry "Community" for every signed-in user, with a badge of
  unread messages (shown as "99+" above 99); on the phone in "More" and as a dot on the "More" button.
  A hub without
  the community (`404` on `GET /v1/community`) hides the entry and stops the job.
- Screen: messages oldest at the top, newest at the bottom, grouped by day; each message shows the display name, the
  sender mark (`#` and four characters of base32 of SHA-256 of the user ID), a "Moderator" badge for moderators, the
  hub's receive time (`HH:MM`; date and time with seconds as tooltip and in `<time dateTime>`), the text with line
  breaks, long words broken, `http(s)` links as links (`target=_blank`, `rel="noopener noreferrer nofollow"`), no
  HTML; own messages aligned right.
  Older messages come by themselves, page by page, as the reader scrolls to them; a conversation has no limit of ten entries.
  A message that fails a check shows "Message
  could not be verified".
  Deleted messages show "Message removed" (by the author or by moderation).
- Composer: textarea, Enter sends, Shift+Enter breaks the line, a send button (phones), character counter near the
  limit.
  Before the first own post the screen shows the display name (from the user's newest own message, else the
  `member.profile` in the active org; editable; remembered per user in the browser) and: "Your name is visible to
  all users of agent.dfx.swiss.
  Community messages are readable by every user – do not share confidential
  information here. agent.dfx.swiss never asks for codes or passkeys in the community."
- Every visit of the screen while the client runs reads `GET /v1/community` and the newest page of messages again, as a start with the screen open does.
  The screen then shows that page and what is newer; the older pages loaded before are dropped (scrolling to them reads them again).
  Every row of that page is checked and opened again from the bytes the hub returned, the rows of a page side by side.
  What the client holds shows meanwhile, the screen carries `data-read` once that read is back and the client is ready (`06-web.md` §12.2a), and a failed read shows its catalog error with "Try again".
- States: loading; waiting for the key ("Community is being unlocked …", after two minutes "… as soon as another user
  is online"); empty ("No messages yet – write the first one"); muted ("You have been muted in the community");
  errors through the error catalog; offline like the rest.
- Message menu: the row's `actions` from the hub (§4.1) - "Delete" on an own message and on one of the user's own agent, "Remove" and "Mute author" for
  a moderator - each confirmed; no menu without actions.
  A moderator sees the list of muted users (with the last known
  name and mark, else the mark) and can unmute.
  The dialog reads and shows the newest ten (`limit=10`); with more, "Show all {n}" with the hub's `total` leads to their list page `/community/mutes`, which reads 100 at a time while it is scrolled (`06-web.md` §12.3c C5), with a search over the names and the orders newest first, oldest first and by name; above 1,000 the link says "Show all, more than 1,000".
  The names on the list page come from the loaded messages: opened directly it reads the newest page of messages as a visit of the screen does, after the screen it keeps the pages loaded there and pulls what is newer, and while it is open it follows the messages.
  A user who wrote none of the loaded messages shows the mark alone; a failed read of the messages is said above the list with "Try again".
- Background job `community`: join, bootstrap, request and open the key, serve requests (§4.2), the hub's unread
  count.
- Settings section "Account" shows the user ID with a copy button (needed by the operator to grant the moderator role).

## 7. Operator CLI

`agent-hub community moderator grant --user ID`, `… revoke --user ID`, `… list`, all with `--key-file F --hub URL`
like `agent-hub platform` (root-signed requests, pinned hub key).
Output: one line per moderator / the result.

## 8. Tests

Hub: every endpoint, check and error of §4 with real PostgreSQL, including a wrong-key rejection, a wrap of a
non-holder, a wrap for a rejecting user, a request that names another user, `author` ≠ caller, re-posting a deleted
ID, a muted user repeating an earlier post, two concurrent epoch creations, the lease and the frame coalescing, the
stored figures of every reader equal to a count of the messages, `key`, `mute` and `read` frames reaching only the affected user (for an agent: its user's channel), two concurrent mutes of one
person through different IDs changing it once, the audit rows (no names), the backup tables, the column map
(ADR-046), the org wrap endpoint refusing the `community` scope, and a zero-knowledge test that writes messages with
canary text and names and scans every table of the hub database and the published frames for them.
Contracts:
schemas, fixtures, vectors in Python and TypeScript.
Web: Vitest for the core (formats, store, job) at 100 %;
Playwright on desktop and phone: two users of different orgs chat live; history after a new login; a freshly invited
user reads and writes; moderation removes and mutes; the rate limit message; deletion reaching an open client.
