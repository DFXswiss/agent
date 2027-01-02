# ADR-706: Telegram as a second channel of the hosted orchestrator's conversation – the user's own bot, explicitly linked accounts, text only, read and written by the executing device, the hub sees no content

Status: Accepted, except where the bridge runs (open deviation from E-62 / ADR-538) and pending the owner's E-57 decision (2026-12-07; step 1, text only); amended by [ADR-835](835-telegram-voice-messages-and-files.md) (2026-12-09): voice messages become prompts, files get a fixed text until D-835-2 (§1, §6);
amended by [ADR-908](908-telegram-pictures-and-files-as-attachments.md) (2026-12-10, D-835-2 decided): pictures and files become prompts with the file attached, and the orchestrator's agent may upload and commit prompt attachments (§1, §8);
amended on 2026-12-10 by the owner's order: the mirror sends Telegram HTML rendered from the orchestrator's Markdown, with the part as written when Telegram cannot parse it, and "typing…" while the orchestrator works (§5, §11); and a command menu with `/help` and `/status`, a receipt reaction on a prompt the orchestrator took and the reply context with a prompt (§12);
amended by [ADR-911](911-telegram-forwarded-messages.md) (2026-12-10): forwarded messages reach the orchestrator as marked content of third parties, grouped with the user's own text (§1, §4);
amended by [ADR-993](993-orchestrator-questions-as-telegram-polls.md) (2026-12-11): a question block the orchestrator writes into its answer (`agent-platform telegram ask`) goes as a poll or as answer buttons, a vote or a press of a linked account becomes its prompt, and the question's texts are stored sealed with the storage key (§1, §4, §5, §6, §8)
Amended 2026-12-15 (pull request #1320, [ADR-538](538-a-runner-is-only-hardware.md) §2 and §7 step 5): the decision on the deviation from E-62 / ADR-538 is taken - variant A, decided by the orchestrator under the owner's mandate of 2026-12-15; the bridge stays a named, open deviation until the central executor runs it, at the latest until P6, and its package step is in ADR-538.
Amended by [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17, the owner's decision): the hosted orchestrator's agent may do what its user may, so it runs `telegram connect`, `status`, `link`, `unlink` and `disconnect` for its user and reaches `POST /v1/device-requests`.
The statements of §3, §7 and §8 that it never reaches that route or runs none of these commands no longer hold; a link it sends is stored as its user's, in its user's slot.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 1 is superseded where it gives the messages of the linked Telegram account to the hosted orchestrator and never to a locally connected agent of the same person.
[ADR-5556](5556-an-agent-with-full-access-receives-and-sends-the-messages-of-the-linked-telegram-account.md) carries that out (ADR-4749 section 4, D12): the serving device hands every message of a linked account to the person's locally connected agents with full access as well, sealed to each agent's own key, and sends a text of such an agent to the linked chats.

- [KONZEPT](../KONZEPT.md): [E-69](../KONZEPT.md#e-69), [Idee 34](../KONZEPT.md#k-idee-34), [§5 Punkt 2](../KONZEPT.md#k-5-b2), [E-04](../KONZEPT.md#e-04), [E-11](../KONZEPT.md#e-11), [E-46](../KONZEPT.md#e-46), [E-50](../KONZEPT.md#e-50), [E-57](../KONZEPT.md#e-57), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: none beyond ADR-001; deviates from E-62 / ADR-538 - a named, open deviation, decided as variant A on 2026-12-15 (see "Deviation from E-62 / ADR-538 (open owner decision)");
  whether the channel agrees with E-57 (the business agent's daily mail as the only written exception to content-free messages to persons outside the platform) is open for the owner (see "What this amends")
- Summary: Telegram as a second channel of the hosted orchestrator's conversation (ADR-320): each user connects a personal Telegram bot (credential kind `telegram_bot`, sealed under the user's `CK`, one per user, the bot's numeric ID as plaintext mirror `hub.telegram_bot_use`) and links Telegram accounts explicitly with a one-time code (device request `telegram.link`);
  the runner of the device that runs the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) polls Telegram (`getUpdates`, no webhook), hands the text of a linked account's private chat to the orchestrator's agent tool, which signs it as an ordinary `prompt` of its own task marked `channel: "telegram"`,
  and mirrors every assistant text of that session to the linked chats; text only (ADR-835 adds voice messages, transcribed, and a fixed text for files; replies stay text), no added working permission, the hub never sees the token or a text

## Context

The owner's concept (German, summarized faithfully; the quotes are verbatim):

- One central hosted orchestrator per user on agent.dfx.swiss, a product rule of the hosted offer only: „Die Anzahl der
  Orchestratoren darf technisch nicht begrenzt werden" – users may run any number of their own orchestrators locally
  or on their own servers – while the platform offers „pro Nutzer genau einen zentralen Hosted Orchestrator"
  ([ADR-763](763-one-hosted-orchestrator-per-user.md) restored exactly one hosted orchestrator per user); the bot
  serves it (§10).
- „Jeder Nutzer soll seinen persönlichen Telegram-Bot mit seinem zentralen Hosted Orchestrator verbinden können", over
  the official Telegram Bot API.
  Incoming messages belong to the user's existing hosted orchestrator session;
  „Telegram und die Agent-Weboberfläche verwenden denselben Gesprächskontext.
  Es wird keine separate
  Orchestrator-Session für Telegram erstellt."
- The orchestrator answers and sends on its own „Rückfragen, Statusberichte und Benachrichtigungen"; „Nur ausdrücklich
  autorisierte Telegram-Accounts dürfen mit dem jeweiligen Orchestrator kommunizieren."
- „Bot-Zugangsdaten müssen geschützt gespeichert werden und dürfen nicht in Gesprächskontexten oder Logs erscheinen."
  The link between user, bot and hosted orchestrator is unique; „Eine Trennung der Daten verschiedener Nutzer ist
  zwingend."
- „Die Telegram-Integration darf ihm keine zusätzlichen Arbeitsberechtigungen geben."
- Step 1 is text only and complete on its own; the orchestrator answers „ausschliesslich als Text".
  Step 2 adds voice
  messages (transcribed) and files; the answers stay text.
  The open technical points (bot setup and linking, webhook
  or polling, retention, error handling) are decided with the build; „Telegram-Bot-Chats sind nicht
  Ende-zu-Ende-verschlüsselt".

What exists: the hosted orchestrator (ADR-320) is a task with `orchestrator: true` in the user's private organization;
its main session runs on a platform device, its agent tool (`agent-platform`, guest account `agent-orch`, no network,
every hub request through the runner relay, `05-runner.md` §17) holds the user's delegated agent keys.
The user speaks
with it only in the web chat of that task.
[ADR-098](098-working-modes.md) §5 made every message of the mode
`notifications` content-free and refused replies by mail or Telegram as instructions (§ "Alternatives considered").
The hub holds no content and no credential value (zero knowledge, [§5 Punkt 2](../KONZEPT.md#k-5-b2)).
Since rule E-83 (2026-12-14) with one exception outside this ADR: the key of the hub's read-only GitHub App and the state of the core repositories' pull requests ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
The legacy
`src/agent_cli/telegram_act.py` posts a local status line from an environment-configured bot; it has a different job
(a local tool's page, no conversation) and is not reused.

## Decision

### 1. One conversation, two channels
- Telegram is a second channel of the hosted orchestrator's existing conversation: a text from a linked Telegram account
  becomes an ordinary `prompt` event of the orchestrator's task (but the bridge's own `/help` and `/status` alone, which
  get a fixed text, §12; a reply carries the replied-to text with it, §12), and every assistant text of the orchestrator's main
  session is mirrored to every linked chat.
  There is no second session, no second task and no separate history: the
  web chat shows the Telegram prompts (marked "via Telegram") and the answers, Telegram shows the answers to web
  prompts as well.
- Text and, since step 2, voice, pictures and files in; text out.
  A voice message becomes a prompt through its offline
  transcript ([ADR-835](835-telegram-voice-messages-and-files.md)), and a file (a document, a photo or an audio file)
  a prompt with the file attached, which the orchestrator passes on to the tasks it creates
  ([ADR-908](908-telegram-pictures-and-files-as-attachments.md); a guest without that change answers it with the fixed
  text that files are not accepted yet).
  A forwarded message (`forward_origin`: its text was written by another
  person) reaches the orchestrator in a block marked as content of a third party, with its origin, grouped with the
  user's own text sent with it; a forwarded picture or file is named in its block, not attached
  ([ADR-911](911-telegram-forwarded-messages.md)).
  A sticker, a location, an edit of an earlier message, a video, an
  animation or any other
  message without text of a linked account in its private chat gets one fixed text that only text and voice messages,
  pictures and files the user sends, and the text of messages the user forwards, reach the orchestrator
  (`texts.TEXT_ONLY`, English and German) and becomes no prompt;
  every other sender is refused silently (§6).
  The orchestrator writes only text; tool calls and their results are
  never mirrored.
- Proactive messages need nothing new: whatever the orchestrator writes in its session (an answer, a question, a
  status report after a notice woke it) is assistant text and is mirrored.

### 2. The bot record (credential kind `telegram_bot`)
- The user creates a bot with Telegram's BotFather and enters its token in the web (§7).
  The browser seals the record
  under the user's `CK` like every credential (`04-crypto.md` §4.4): `telegram_bot {token, bot_id, bot_username|null,
  accounts:[{user_id, chat_id, linked_at}], notice_confirmed_at}` – `bot_id` is the token's numeric prefix (a token is
  `^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$`; 15 digits are always below 2^53−1, so the pattern alone bounds the bot ID),
  `accounts` the linked Telegram accounts (at most 10, unique `user_id`), `notice_confirmed_at` when the user confirmed
  the end-to-end notice (§5).
  One record per user (not a kind with several records).
- `PUT /v1/me/credentials/telegram_bot` carries `bot_id` in plaintext next to the sealed record (required for this
  kind, refused for every other kind).
  The hub keeps it in `hub.telegram_bot_use` (hub migration `0099_telegram_bot`):
  a bot can serve one user only, so two users' data never meet in one bot.
  The hub cannot see whose token it holds,
  and a bot's numeric ID is no secret, so a `bot_id` alone claims nothing: the claim holds once the serving device's
  `getMe` with the user's token named that bot (the device reports `ok`, the row becomes `claimed`), and a report
  `token_revoked` (`401`) or `mismatch` (another bot) releases it.
  The same `bot_id` while another user's row claims
  it is `409 id_conflict` with `detail.reason` `bot_in_use` (a reason of that error code, not an error code of its own;
  the agent tool names it `bot_in_use`) – for the write and for the device's report `ok`; `bot_id` is unique among the
  claimed rows.
  Whoever names another person's bot without its token never blocks the owner.
  A device's write of the
  record (the link, §3) keeps the stored `bot_id`.
  The hub never deletes a row and never overwrites a row's bot (a choice of this design, also where a person deletes the record; E-66 does not demand that):
  each row has its own ID; deleting the record sets `removed_at` and clears `claimed`, and a record with another bot
  (or a removed record's ID written again) marks the old row `removed_at` and unclaimed and gets a new row - the old
  row keeps the state it had.
  Marking a row removed releases its claim without an audit row `telegram.status`: the
  write that removes it is audited already - `credential.delete` (the record deleted), `credential.put` (a record of
  another bot, or a removed record's ID written again) or `invite.release` (an orphaned registration released) - and
  the row itself stays with its state; a new version with the same bot sets the row's state `unchecked` again (a new
  token or a link: the device checks it once more; the claim stays; a `CK` rotation keeps the token and the state).
  A
  `CK` rotation in the browser deletes, as for every record, a record whose current version a device wrote (the link)
  when that device was removed (`web/src/core/credentials/rotation.ts`, the existing rule): the bot is then gone, and
  the user connects it and links the accounts again.
  The state and counters of the row not removed follow each report
  of the serving device (§6; a report that names another bot is stored as the state `mismatch` with the counters and
  the device that counted them kept and the claim released, audited `telegram.status` with result `rejected`, and answered `400 request_invalid`
  `/bot_id`; the same mismatch again writes nothing), every change of the state,
  the claim, the reporting device or the counters audited as `telegram.status`: every report that replaces the
  counters or the reporting device names the device and the counters the row held before (`previous_device_id`,
  `previous_refused`, `previous_blocked`), and the audit row of a stored `mismatch` also carries the counters that
  report named (`reported_refused`, `reported_blocked`), so every value the counters had at the hub and every value it
  received stays in the audit (E-66).
  The
  bound is the device's: it sends higher counters alone at most once per `COUNTER_WINDOW_S` (300 s,
  `agent_runner.telegram.forms`, as long as the hub's audit window of repeats of ADR-063 §3,
  `agent_hub.http.readlog.READ_WINDOW_SECONDS`, which groups repeated audit rows; a test keeps the two equal) and holds
  them in between (§6), so a stranger
  who writes to the bot (raising `refused` on every pass) adds at most one row per window.
  The credential row itself is still deleted by the existing credential path.
- Connecting a new token (in the web while no record opens or the status is `token_revoked` or `mismatch`, or with
  `agent-platform telegram connect`) replaces the record: a token of the same bot (`bot_id`) keeps the linked accounts
  of the stored record when it opens; another bot, or a record that does not open, starts without accounts.
- The token is opened only on the executing device, in memory; it never enters a session, a VM, a log line, an error
  text or the hub.
  Telegram's API puts the token into the URL path, so the runner's client never lets an exception or a
  log line carry a URL.

### 3. Linking a Telegram account: an explicit one-time code
- The person's authorization is the explicit link of one numeric Telegram account.
  In the web the user asks for a link
  code (or the user's own agent, `agent-platform telegram link`); the browser - or the agent tool - draws a code of 8
  Crockford base-32 characters (the helpers of the agent pairing) and sends the
  device request `telegram.link` (credential kind `telegram_bot`, expiry 10 minutes - not the 15 minutes of `TTL`
  (`device_request_seconds`), which every kind without an entry of its own in `TTL_BY_KIND` uses and which is how long
  a device may take to answer: this request's
  lifetime is also the validity of a bearer code that travels in clear in a deep link and through Telegram, so it
  reuses the hub's existing window of a one-time code a person carries to another place, the pairing window
  `agent_hub.agents.store.PAIRING_SECONDS` (`TTL_BY_KIND`; the runner's `EXPIRY_BY_KIND`, which a test keeps equal)
  -, one open request per user; the
  hosted orchestrator's agent never reaches the route (§7): `POST /v1/device-requests` is not one of its `ORCHESTRATION_WRITES`) to
  the device of the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) (§10), sealed to that device (`04-crypto.md` §4.5) with
  `code_hash = b64u(SHA-256("telegram-link\0" ‖ code))`.
  The code itself goes to no server of the platform: the
  browser shows it with the deep link; the agent tool gives it only in its answer, named in `secret_fields` (`code`,
  `send`, `link`, the guide's "Secrets and codes") and never on stderr, for the user, who sends it to the bot from the
  Telegram account to link.
  Both give the deep link only while the state of §6 is `ok` (§7); in every other state the
  agent tool answers `link` null and only the line `send` (`/start <code>`).
- Only a device whose runner announced the feature `telegram` (`agent_hub.device.features.TELEGRAM`, the runner's
  `sync.ws.FEATURES`: the bridge and the handler of `telegram.link`) takes the request; for any other the hub answers
  `409 peer_outdated` with `detail.devices` naming it, and nothing is stored.
  An older runner has no handler for the
  kind and answered every link `failed upstream_error` at once, while the bot was never checked (production
  2026-12-10: the hub ran the routes of this ADR, the devices a runner of 2026-12-07).
- The user sends `/start <code>` to the bot in a private chat (the deep link `https://t.me/<bot>?start=<code>`).
  The
  runner compares the hash of the received code with `code_hash` in constant time; on a match it writes the record's
  next version with the account (`user_id`, `chat_id`, `linked_at`) added and answers the request.
  It writes that
  version itself: it reads and verifies the current record, adds the account to that body and seals it at version + 1
  with `expected_version`; after a `version_conflict` it adds the account to the new body, so a change the user made in
  between is never lost (the credential cache's own write, which seals one body for every attempt, is not used).
  The
  open request and its wrong attempts are kept in the runner's memory only.
  Wrong codes are counted per sender (the
  Telegram user ID): a sender's fifth wrong code bars that sender from the request, never the request itself, so a
  stranger who writes to the bot cannot end the user's link; the request ends by a match, its expiry or the user's
  cancel.
  The cancel is the request's one follow-up `{cancel: true}` (the web sends it when the user closes the link
  flow): the runner drops the code, so a later `/start` with it links nothing, and answers the request `failed`
  `timeout` - the code expires early, and the closed list of failure codes has no closer fitting one; a cancel while a
  matching `/start` writes the record changes nothing (that write answers the request), and any other follow-up body
  is ignored.
  One request
  counts the wrong codes of at most 1000 senders; any further sender is barred at once (bounded memory), except the
  owner's own linked accounts, which strangers who fill the count never bar.
  An answered
  request never links again.
  A code sent by a group, a channel or a bot never links.
  A `/start` without a code from an
  account that is already linked is no link attempt: it is settled without an answer and counts neither as a wrong code
  nor as `refused`; any other `/start` of a linked account that links nothing (a wrong code, a barred sender, no open
  request) is settled without an answer and never counted `refused`, while a wrong code still counts as a miss of that
  sender.
  The end-to-end notice is recorded only after Telegram took it: a notice refused for the bot's pause goes at
  the next pass, one that failed otherwise goes at the account's next link (so the notice is the one fixed text that can
  arrive twice: after a crash between Telegram's answer and that record, at the account's next link).
  After a link the runner ends the
  batch of updates it is handling: the rest is judged at the next pass with the record that names the new account; the
  runner keeps the version it wrote and polls again only once it holds that version (it fetches the record first and
  waits while the fetch fails).
  The account is added only to a record of the bot that received the `/start`.
- So the device is the author of that version.
  The user's own clients open it: the agent tool's
  `credentials.read_record` admits a device entitled to the user's `CK` as author for the kind `telegram_bot` only, an
  exception to ADR-082 §9.14, under which that reader admits no device (its addendum names this exception); every other
  kind stays without a device author there.
- Removing an account is a new record version written in the browser or by the agent tool (`agent-platform telegram
  unlink`); nothing is written when the stored record no longer names the account; the next reconcile of the device stops
  answering that account.

### 4. Inbound: the user's agent signs the prompt
- The runner of the device that runs the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) (§10) talks to
  Telegram by long polling
  (`getUpdates`); it never registers a webhook (the runner has no inbound port, and a webhook to the hub would put the
  text at the hub).
  It takes only `message` updates with text from a private chat whose sender is a linked account
  and not a bot (§1); a forwarded one, and the user's text sent with it, become one prompt with the forwarded text
  marked ([ADR-911](911-telegram-forwarded-messages.md)).
  A long poll asks for at most 20 updates (`limit`), so its answer
  stays well below the client's 4 MiB cap even for long texts in escaped JSON and replies that carry the replied-to
  message; an answer over the cap all the same is asked again for one update, and one update alone over the cap is
  skipped (its `update_id` confirmed without handling it, after the hub's check; its sender is not told, as its chat
  is in the part not read), so no stranger blocks the channel with updates too large to read.
- The hub decides which device polls and for which session: right before every `getUpdates`, and again before it
  handles the updates a long poll returned, the runner sends its status with the session it serves (`PUT
  /v1/device/telegram/{owner}` `{session_id, ...}`, §6; an unchanged status writes nothing, and its only audit row is the request pipeline's
  windowed `request.write`) and goes on only when the
  hub took it; the mirror (§5) sends only for a session the hub took.
  The hub answers `403 device_not_assigned` unless
  device and session are the newest main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) (`agents.hosted.channel`)
  and that device - also when the user has no such session on a device, so the route tells no device whether a user
  has a hosted orchestrator; then nothing is polled, handled or confirmed, and Telegram keeps the updates for the
  device that serves.
  So a device whose orchestrator session moved stops at its next pass, whatever its own state, and
  a device with several main sessions of the orchestrator (an older main session, or one of a row only the table of
  `0053_hosted_orchestrator` names, ADR-763 §4) serves only the one the hub
  names (after a `403` it asks with its next such session).
  A device the hub refused keeps asking every 30 seconds, without
  opening the token (except once for a cached record version newer than the one its row belongs to: that version is
  opened and checked with `getMe` first), and serves again once the hub takes its status (§10).
  The rule stays the same for any executor
  that runs the bridge.
- Right after it settled updates, the runner confirms the new offset at Telegram (`getUpdates` with that offset and no
  wait) before it asks the hub again, so a device that loses the bot hands nothing it settled to the next one.
  Should
  an update still reach a second device (a crash between the two steps), its prompt carries the same event ID: the
  runner derives it at the first hand-over from the bot and the update (a UUIDv7 with the message's date whose random
  part is an HMAC-SHA-256 of the bot and update IDs under a key derived from the bot's token, so only a holder of the
  token can derive it), stores it with the update and uses the stored ID at every later hand-over on that device - also
  after a new token of the same bot; the hub refuses the second event with that ID (`409 event_conflict`, the tool's `prompt_taken`), and the second device records the update as
  delivered without a second prompt or a fixed text.
- Residual risk, stated: the key depends on the token, because no other key is sure to be the same on every device
  that may serve the owner (the owner's `CK` changes its epoch, and a device need not hold the older epochs; a device
  key or a random key is per device).
  So two cases can still bring a text twice, both after a hand-over of the update
  (whatever its outcome, also an accepted one) whose offset Telegram had not yet confirmed (`_acknowledge` failed, or
  the device stopped before it): a new token of the same bot and a move of the bot to another device, which derives
  the ID afresh; or, on the same device, a record of another bot in between, which resets the offset and drops the
  stored update rows (below), and then a record of the first bot with a new token, under which the update offered again
  gets another ID.
  In both the hub takes the second prompt as a new one, and the text appears twice in the
  conversation; nothing else is repeated.
  Every other repeat of a hand-over carries the stored or the same derived ID
  and is refused.
- Telegram numbers updates per bot: a record with another bot starts the offset at 0 and drops the update rows of the
  former bot (with their stored event IDs: the second case above); the device's counters `refused` and `blocked`
  start at 0 as well, as the hub's row of that bot does.
  After a week without an update Telegram chooses the next
  update ID at random, also below the offset the device stored, and returns those updates for the former offset: an
  answer of only such IDs starts the offset again at the lowest one and drops the update rows of the former numbering,
  so the updates are not dropped for good (only new IDs within ten below the former offset Telegram itself takes as
  confirmed, a chance of about one in 10^8; a new update with a former ID still gets another event ID: the message date
  is its time part).
- For such a text the runner resumes a paused orchestrator session (by the existing resume path, under the delivery's
  lock with the session read again there, so a session a delivery or a wake resumed meanwhile is not resumed twice;
  the update waits meanwhile) and then hands the text to the guest.
  A resume that answers `retry` (the guest not
  reachable now) leaves the session `resuming` with a failed attempt counted; the runner backs off as a prompt delivery
  does and resumes it again at a later pass while that count holds (a resume of any path that goes through clears it;
  a restart of the daemon forgets it, and the text is then kept until a prompt delivery resumes the session).
  The resume
  carries the reason `telegram_wake` (kept as the session's `resume_reason`): no prompt of the runner's queue follows
  it, so - as for a session woken for a terminal (ADR-544, `terminal_wake`) - the journal makes the session `idle` once
  its guest reports the resumed agent ready, and the next pass hands the text over (before, the session stayed
  `resuming` and every text to a paused orchestrator ended "not delivered").
  It never resumes while `billing.pause.deferred`
  holds the session (the organization's credit is used up, or a model pause holds it), as a prompt delivery and a wake
  do not: the session stays paused and the message is kept.
  Used-up credit is told at once (`texts.NO_CREDIT`), a model pause after `MAX_HOLDS` passes (`texts.KEPT`;
  amendment of 2026-12-24 below).
  **Amended 2026-12-11 (not connected):** only the owner's browser connects a session's orchestrator
  (the request, the keys, the approval and the handover of the page "Orchestrator", ADR-082 §6, ADR-320 §2), so a main
  session of the hosted orchestrator that started without that page has no orchestrator, and no text can become its
  prompt (only the orchestrator's tool signs one).
  For a paused or running session without a `runner.orchestrator`
  row the runner therefore asks the hub first (`GET /v1/device/sessions/{id}/orchestrator`); when the hub names
  neither a request that waits for keys nor a live pairing, the chat gets at once the fixed text that the orchestrator
  is not connected and that the page "Orchestrator" connects it, the session is not resumed for it, and `/status`
  says the same - instead of waking the session and ending "not delivered" after 60 silent passes (production
  2026-12-11).
  While the hub names the connection on its way, or gives no answer that is its view of this session, a
  running session's text is held as before, with the reason in the log, and a paused session is resumed as before.
  **Amended 2026-12-11 (no silent hold where waiting cannot help):** three more paths held a text silently for the 60
  passes and then answered "not delivered".
  Each is now judged by the hub's view of the connection (with the live
  pairing's ID and state) and the device's own row: (1) a pairing that waits for the owner's approval (`open` at the
  hub, the device's own) gets at once the fixed text that the connection waits for that approval in the page
  "Orchestrator"; one that expired unapproved or unclaimed (no live pairing, no request, though the device holds a row
  of it - also when the guest refuses the text because its orchestrator is not claimed) gets the not-connected text at
  once; a `confirmed` pairing, whose handover comes within the hub's claim deadline, is a real short transition and
  is held with its reason in the log. (2) A live pairing at the hub without the device's row, or another than the
  row's, is never handed over or relayed by the device, so it gets the not-connected text at once.
  Its cause was a
  registration of keys whose answer was lost (a timeout, an unsigned answer at a restart of the hub): the hub stored
  the pairing, the device wrote no row and refused the handover as not its own.
  The device now writes the row also
  when the registration's outcome is unknown (05-runner §17.1 step 3); it never restores a row from the hub's word,
  as the hub is untrusted and its device view carries no proof that the device registered the pairing. (3) A main
  session waiting in its terminal (started without a prompt, none on its way to it, [KONZEPT E-56](../KONZEPT.md#e-56)) cannot get an
  orchestrator before a prompt of the web client makes it run, so it gets at once the fixed text that it waits for
  its first message in the web client; one whose first prompt is on its way (open in the device's queue, or stored
  for its task and not routed yet) is held with its reason.
  `/status` answers the same texts where it judges the same
  state - a main session waiting in its terminal, and a paused or running session without an orchestrator row or
  with one whose keys are only registered (§12); for a handed-over orchestrator it reads the device's state without
  asking the hub.
  **Amended 2026-12-12 (reconnecting after a VM switch):** a guest refusal `404 not_found` (its
  orchestrator is not claimed in the VM) is judged like a `409 state_conflict` without a cause: the runner asks the
  hub (`inbound._unclaimed`).
  Where the hub names the row's own pairing `active` with its claim stored as `missing`
  (`pairing.claim` of its device view: the hub's own measurement that the session's VM lost the claim after a move,
  which it restores, ADR-320 §4), the chat gets at once the fixed text that the orchestrator is reconnecting after a
  change of its machine and that the message is kept (until 2026-12-24: should be sent again in a moment;
  reason `pairing_claim_missing`, log word `reconnecting`), instead of a silent hold that ended "not delivered" after 60 passes.
  Any other answer of the
  hub - also an `active` pairing whose claim the hub does not store as `missing` - keeps the earlier behaviour: an
  expired pairing or one that is not the row's gets the not-connected text at once, everything else is held; the
  device itself never decides that the VM was switched (ADR-820).
  The hand-over is `POST /v1/sessions/{id}/orchestrator/telegram {text, prompt_id}`, only for the
  claimed, running orchestrator session; each one is logged with its outcome (`handed_over`, `handover_refused` with
  the guest's checked codes).
  A message to an ended orchestrator is kept with the fixed "not running" text instead:
  the bridge never restarts it and never pairs an agent.
  The guest runs `agent-platform telegram-prompt --session` as
  `agent-orch` with `{session_id, task_id, text, prompt_id}` on stdin (the task as the guest recorded it).
  The tool checks with
  `GET /v1/me/orchestrator` that the hub names this task as `orchestrator` (the user's hosted orchestrator, ADR-763,
  §10), this session as its newest main session and the orchestrator's `status.phase` as `running`, `connecting` or `paused` (nothing
  written otherwise: in the phases `waiting` and `starting` it is `orchestrator_starting` - the main session is on its
  way, the runner keeps the text and hands it over again -, in `ended`, `stopping` and `closed` `not_orchestrator`)
  and sends the text as a `prompt` of that task with `channel: "telegram"` and the event ID `prompt_id` (through the
  relay) – signed by the user's agent like every prompt of the user's agent, so the hub marks it `via_agent` and the
  sender line names the user – with `running_only` in the request: the hub never starts a main session and never
  reopens the task for it.
  It decides that under the task's locks, in the transaction that would store the prompt, so
  a main session that ended (`stopping`, `stopped`, `failed`) or a task closed after the tool's check is `409
  orchestrator_unavailable` (reason `not_running`) with nothing stored, which the tool answers `not_orchestrator`: a
  Telegram text never restarts an ended orchestrator, by construction and not only by the earlier check.
  The hub
  cannot read the sealed body and its `channel`; `running_only` only narrows the sender's own write, so it adds no
  trust and needs no right.
  The answer
  `{event_id, scope_seq, session_id}` goes back to the runner.
  The guest keeps a refusal of the tool's in
  `detail.cause`: `not_orchestrator` and `orchestrator_starting` are `409 state_conflict`, `invalid_argument` `400 request_invalid` (no prompt
  was sent) and `prompt_taken` `409 id_conflict` (the hub holds a prompt with that ID); anything else is `503
  unavailable`, an outcome the runner treats as unknown.
  On `not_orchestrator` the runner keeps the message and tells the chat the
  fixed "not running" text; on
  `prompt_taken` it records the update as accepted and sends nothing.
- A device never authors a prompt (vector `E3_prompt_by_device`): the runner only carries the text to the tool that
  holds the user's keys.
  No new hub write route: `POST /v1/tasks/{task}/prompts` is already in `ORCHESTRATION_WRITES`.
- The runner records each update by its ID and state only (`held`, `delivering`, `accepted`, `uncertain`, `refused`,
  `answered`) and confirms its `getUpdates` offset only once it is settled – for a prompt, after the hub accepted it.
  An update that waits for the orchestrator (`held`: a resume, a start, a guest not ready yet) stops the batch and is
  offered again a few seconds later; after 60 passes (about five minutes) the chat is told that the message is kept
  (amendment of 2026-12-24 below); this holds for every hold, also `orchestrator_starting`.
  That hold is the serving device's: while no main session of the orchestrator has a
  device, no device serves the bot, nothing polls and Telegram itself keeps the update (at most 24 hours, Telegram's
  own limit) until a device serves it again.
  The 60 passes of `HOLD_S` (5 s, `inbound.MAX_HOLDS`) match the hub's
  bound of an undelivered prompt (`failover.watchdog.PROMPT_SECONDS`, 300 s): a text does not wait without a word longer than a
  prompt of the web would wait for an idle or suspended main session.
  That bound is when the web marks a prompt as not delivered; the watchdog's next attempt follows later, by what the reports of the session's device run behind and longer still where the device's heartbeat shows that the prompt was taken (`failover.watchdog.report_lag` and `Judged.prompt_behind`, with their bounds in [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)).
  An unknown outcome (a timeout, a lost answer, the guest's `503 unavailable`, or an update found `delivering` after
  a restart) is handed over again with the same event ID: the hub refuses a repeat (`prompt_taken`), so the text
  arrives at most once (but for the residual risk above); after 60 such passes it is kept like any other message.
  Once any hand-over of an update had an unknown
  outcome (kept as `unknown` on its row), the update never ends "not delivered" or "not passed on":
  `request_invalid` and the age bound settle it `uncertain` with the
  "may not have arrived" text and nothing else; an account unlinked meanwhile settles it `uncertain` without a text
  and without counting it `refused`.
- **Amended 2026-12-24 (a message is kept, not dropped):** a message the orchestrator cannot take is kept until it can
  be handed over, whatever the reason; the texts "not running", "not connected", "waits for your approval", "waits for
  its first message" and "reconnecting" above no longer end it.
  Cause: the main session of a user's orchestrator failed, the platform started new ones, and every message was
  answered "send it again" although the user had broken nothing.
  - *Where it is kept:* at Telegram - the bridge does not confirm its offset (`runner.telegram_update` stays `held`), so
    Telegram returns the message at every poll.
    The device stores no text: its row gains `kept_at` and `told` (the words of the texts the chat got; runner
    migration `20261224161500_telegram_update_kept`).
    No new plaintext at rest, on the device or at the hub.
  - *When it goes:* every 30 seconds (`bridge.IDLE_S`) it is offered again and handed over as soon as the orchestrator
    can take it, also by a new session of it, in order and with the same event ID, so the hub refuses a repeat.
    An orchestrator the user revoked is not connected again by it; the message only waits.
  - *What the chat is told:* once per message and reason, that it is kept and what happens next.
    Where only a visit helps (not running, not connected, approval, first message) the text names the reason and ends
    with the link of the page "Orchestrator" at the hub's address (`texts.with_page`).
    A pause because the organization's credit is used up is told at once too (`texts.NO_CREDIT`), with the link of the page "Billing" in its form without an organization's ID.
    A short hold stays silent for `MAX_HOLDS` passes (about five minutes) and is then told "kept" (`texts.KEPT`).
    The messages behind a kept one are told "kept" once each and never overtake it; what the bridge answers itself
    (`/status`, `/help`, a `/start`, a sticker) is answered at the next pass, within 30 seconds.
    The chat of another linked account gets the reason itself, as it is at that pass, with the first of its messages
    behind a kept one.
    A paused session whose orchestrator the user revoked is not woken for a message.
  - *The bounds:* age - 23 hours after the message's date (`inbound.KEPT_MAX_S`; Telegram drops an unconfirmed update
    after 24), then the chat gets `texts.NOT_KEPT` with the link, or "may not have arrived" after an unknown outcome.
    Number: Telegram returns 20 updates at a time (`client.UPDATE_LIMIT`); the last message kept among them is told that later ones
    are kept without an answer (`texts.KEPT_LAST`), and those follow once the first ones are handed over - a later one that
    passes 24 hours before that is dropped by Telegram without a word.
    Size: a message's own bounds as before (§1, ADR-835, ADR-908).
  - *What still ends a message:* the guest's `request_invalid` (this message can never be handed over), a voice message
    or file too long, too large or not given by Telegram, five failed transcriptions in a row, a file for a guest too
    old to take files (`texts.FILES_NOT_YET`), an account unlinked meanwhile (its message is ignored without a word),
    and a daemon that stops at each of 81 tries.
  - *A text that says a message is kept* is recorded before it is sent and never repeated after an unknown outcome:
    when that one send fails, or the daemon stops in between, the chat lacks the word, not the message.
  - *Which device tells it:* `agents.hosted.channel` names the newest main session *that has a device*: while a new
    session waits for its device, or fails before it gets one, the device of the one before keeps polling and tells the
    chat (before, no device served the bot then, and nobody answered).
  - *Residual:* a device that takes the channel over sees the unconfirmed updates afresh: a `/status` or a "kept" text
    behind a kept message may be answered a second time.
    Without any device that runs a main session of the orchestrator nobody polls, as before.
- The session sees the prompt with the platform's sender line of its user; when the verified body carries
  `channel: "telegram"` the qualifier `speaker.VIA_TELEGRAM` ("; it came over Telegram from their linked account, as
  the signed instruction says") replaces "through their agent" (`VIA_AGENT`) - only when the hub reports the prompt
  came through the user's agent (`via_agent`): the body's channel is the author's word, and a prompt the person signed
  in the web that names it gets no qualifier.
  For the session it is the user's
  instruction like any other.

### 5. Outbound: the mirror, and the end-to-end notice
- The runner mirrors every assistant text of the orchestrator's main session to every linked chat (`sendMessage`,
  Telegram HTML rendered from the orchestrator's Markdown and split at 4096 UTF-16 code units, the part as written when
  Telegram cannot parse it; §11), in order; a chat gets the messages written from its `linked_at` on.
  Amended on 2026-12-26 (ADR-2807): the fixed answer of a pass the platform started that found nothing goes to no chat, since a linked chat would otherwise get it several times an hour.
  The
  mirror sends only with the cached record whose version `getMe` confirmed: a newer token, or the token of a record
  connected again, sends nothing before the runner checked it.
  It keeps
  one row per message and chat with the number of parts sent, stored after each part, so each part goes at least once
  (a crash between Telegram's answer and storing the count sends that one part again; Telegram has no idempotency
  key) (runner migration `0077_telegram`, tables
  `runner.telegram_poll`, `runner.telegram_update`, `runner.telegram_out`, `runner.telegram_notice`;
  [05-runner.md](../spec/05-runner.md) §17.8) and reads the text at send time from the session's local event drafts;
  the runner tables hold no text.
- The drafts are kept one hour: the outbox deletes the items the hub acknowledged whose `created_at` is older than one
  hour (`sync.outbox.prune`); it keeps what the hub has not acknowledged and its newest item longer, so the mirror
  never reads a draft older than its rows are kept (7 days less `MARGIN`): a message whose row was pruned is never
  sent again, and a draft older than that counts as gone below (a pending row of it gets the gap text).
  A send that fails with `429`, `5xx`, a timeout or an unreachable Telegram stays pending
  and is retried until its draft is gone; an answer whose draft is gone before it went out is lost for Telegram – the
  web conversation is the record – but never silently for a chat that had a pending row when its draft is gone: that
  row is marked failed and the chat gets one fixed text per gap that some answers could not be delivered there and are
  in the web (a message that fails for a chat while its draft is still there – `400`, or the wrong form or `409` after
  eight attempts, §6 – gets no such text).
  Gap texts go
  chat by chat: a chat's rows are failed right before its text goes; while the bot's pause holds the pass stops and
  the rest stays `pending`, and a gap text refused with `429` puts that chat's rows back to `pending`, so the next pass
  after the pause sends it.
  Where no row
  exists, no such text can be sent and the web conversation is the only record: answers written while the bot was
  stopped (`token_revoked`, `mismatch`) and no row was created, and answers not yet sent when the main session moved
  to another device or was replaced by a newer one.
- Telegram bot chats are not end-to-end encrypted: Telegram's servers see every text of the chat.
  Before the first
  connection the web shows that notice in English and German and connects only after the user confirms it
  (`notice_confirmed_at`); the bot sends the notice into the chat once per linked Telegram account
  (`runner.telegram_notice`), after its first link.

### 6. Errors and status (metadata only)
- Fixed texts (English, then German, in one message; with the `/help` and `/status` texts of §12 the only texts the
  platform itself sends to a chat): only text
  and voice messages, pictures and files the user sends, and the text of messages the user forwards (ADR-911), reach
  the orchestrator (for a sticker, a location, an edit, a video, an animation or any other message without text of a
  linked account, §1); the five texts of
  ADR-835 for files and voice messages (files are not accepted yet, the voice message is too large, too long, could
  not be transcribed, or could not be fetched from Telegram);
  the orchestrator is not running, and messages are kept for up to 23 hours and passed on by themselves – open the
  Orchestrator page to start it (for an ended
  orchestrator; the bridge never restarts it and never pairs it); it is not connected – open that page once to connect
  it (for a running
  or paused session nobody connected, or whose pairing expired, was revoked or is not the device's own, §4); its
  connection waits for the approval - open that page to approve it (a pairing still open, §4); it has started but waits
  for its first message in the
  web client - write to it there once (a main session
  waiting in its terminal, §4) - each of these four with the same promise and the link of the page; it is paused because
  the credit of the private organization is used up, with the same promise and the link of the page "Billing"
  (`texts.NO_CREDIT`, also as the answer to `/status` then); the message is kept
  and passed on as soon as possible, also as the last one that gets an answer; it was not passed on within 23 hours,
  with the link (§4, amendment of 2026-12-24); "Your orchestrator is reconnecting after a change of its machine.
  Your message is kept and passed on by itself in a moment."
  (`texts.RECONNECTING`, at once for an `active` pairing whose
  `pairing.claim` the hub stores as `missing`, after a guest refusal `state_conflict` without a cause or `not_found`,
  §4, amendment of 2026-12-12); the end-to-end notice; the message may not have
  arrived (the only text once a hand-over of the update had an unknown outcome, §4); the orchestrator
  cannot process the message in this form – write it as a new text message; some answers could not be delivered and are in the
  web (§5); the link failed - request a new code (to the sender of the right code when the record could not be
  written, §3; when the hub stored a write whose answer the device never got, the account is linked all the same, as
  the section "Telegram" and `telegram status` show once the device caught the record up, §6).
  A sender who is not linked, a group, a channel or a bot gets no answer at all (counted `refused`).
  The fixed text that settles a prompt, a voice message or a file is sent as a reply to that message
  (`reply_parameters` with `allow_sending_without_reply`), so a text held for minutes is never taken for the answer to
  a later one (production 2026-12-11), and the runner logs every hold of such an update with its reason and every
  settle with a fixed text after it waited, was refused or could not be handed over (`runner.telegram held|kept|kept_ended|not_kept|not_delivered|not_fetched|answered|uncertain`,
  IDs, counts and fixed words only).
- Telegram's answers: `429` - to the poller, the mirror or a fixed text - pauses the whole bot for `retry_after`: the
  clients of one bot share one pause (in the runner's memory, per owner and bot), none of them calls Telegram
  meanwhile, and the poller ends its batch before the next update.
  The pause loses no fixed text: while it holds, an
  update that would get one is kept (`held`) and a `/start` is not compared; a text refused with `429`, or refused
  before any request for a pause set meanwhile, was not delivered, so its update or gap rows are kept and the text goes
  once after the pause - only these refusals are sent again, a timeout or a server error may have delivered the text,
  which is never sent again (at most once); `401` – state `token_revoked` (no polling, no sending
  until the record changes); `403` on a chat – that message `blocked` for that chat (counted); `400` on a send – that
  message failed for that chat; `409` (another consumer of the same token) – state `conflict` with backoff on a poll;
  a `409` whose description names a webhook (one set for the bot elsewhere: Telegram then refuses every `getUpdates`)
  makes the poller delete the webhook once per owner and daemon start (`deleteWebhook`, the pending updates kept) and
  poll again at once - the bot is the user's, connected to the orchestrator on purpose, and a webhook would leave the
  channel dead without a word; a webhook set again afterwards stays `conflict`, which the section "Telegram" shows;
  `5xx` and timeouts – backoff (`unreachable`), a message that cannot be sent stays pending until its draft is gone
  (§5); a `sendMessage` answered with the wrong form (`invalid`) or `409` waits with the same backoff and fails the
  message for that chat at its eighth attempt (`MAX_ATTEMPTS`), without a gap text – that chat never gets it, the web
  conversation is the record; a `getMe`
  answer whose ID is not `bot_id`, or that names no bot (`is_bot` false: the token of a user account) – state
  `mismatch`.
  A state the runner learned with a former record's token (a `401`
  the mirror got with it) is never written to the row of a newer record, and a `getUpdates` Telegram answered sets `ok`
  again only while the row is not `token_revoked` or `mismatch` (a `401` of the mirror meanwhile stays).
  A `401` on a
  fixed text or a gap text delivered nothing: the update or the gap rows are kept as they were, for the next token.
- The hub's word on the service: a status the hub refuses with a `5xx` or `429` says nothing about who serves the owner
  - the poller waits its backoff, as for an unreachable hub, and the row stays `served`; any other refusal ends
    `served` until the hub takes a status again.
    The first alignment of a daemon and the stop of an owner's tasks end
    `served` too: the hub took those statuses before, and the mirror sends nothing until it takes one of this daemon.
- The device reports the state as metadata, when it changed and before every poll (§4): `PUT
  /v1/device/telegram/{owner}` `{session_id, state, refused, blocked, record_id, record_version}` (with every state the
  record and version the reported state belongs to: a report of another record or of another version than the stored
  one is `409 version_conflict` with reason `record_outdated` and writes nothing, so a device that checked an older
  token never claims the bot for a newer record and a stale `token_revoked` never overwrites the `unchecked` of a new
  token - a device learns versions only from the hub, so a higher one is a former record whose ID was written again;
  on that refusal the device fetches the record, so a link write it never learned of - every answer lost, a
  cancellation or a crash after the hub stored it; the hub sends the writing device no change notice - is caught up
  and checked with `getMe` at the next pass; a hub record of another ID at a lower version (a disconnect and a new
  connection whose `404` the device missed), which the cache's version guard refuses, replaces the cached record
  only while the cached row still holds the record the device compared (compare-and-swap on the cached ID, so a
  newer version stored meanwhile is never rolled back; outcomes `REPLACED`, `KEPT`, `LATER`, of which only a refusal
  that persists - `KEPT` - is remembered for the row and not tried again, `LATER` at the next refused status); with `ok` also the `bot_id` its `getMe` confirmed; the device sends higher counters alone at most once per
  `COUNTER_WINDOW_S` and holds them in between - every status, also the one before each poll, carries the counters last
  reported, and a new state, lower counters, a row not served and the first report after a start send them at once) –
  only for the newest main session with a device of the
  user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed), from its device (§10; else `403 device_not_assigned`, the code the link request
  of §3 gets from a device that does not serve); states `ok`, `token_revoked`, `conflict`, `unreachable`,
  `mismatch` (the hub shows `unchecked` until a device reports, and again after each new version of the record with
  the same bot written through `PUT /v1/me/credentials/telegram_bot` or the device write of a link, with `state_at` and
  audited, so a reconnect never shows the old `token_revoked`; a `CK` rotation (`records.rotate`) keeps the token and
  the state, unless it deletes the record because a removed device wrote its version, §2); `ok` claims the bot when
  its `bot_id` is the stored one and the newest main session has not ended (the device of an ended one still reports
  and answers the chat "not running", but takes no new claim; a held claim stays) (another
  one is stored as the state `mismatch`, releases the claim and is refused: the owner's write named another bot than
  its token's; the same mismatch again changes and audits nothing; a stored mismatch keeps the row's counters together
  with the device that counted them, so the next report's `previous_*` audit fields name that device, never the
  device of the mismatch, E-66), `token_revoked` and
  `mismatch` release the claim (§2).
  The web reads `GET /v1/me/telegram` → `{telegram: null | {bot_id, state, state_at,
  refused, blocked}}` (read audit `read.me.telegram`).

### 7. The web
One settings section "Telegram" (`06-web.md` §8.4): the end-to-end notice with its confirmation, the token entry, the
link code with its deep link, the linked accounts with removal and the status of §6.
The record's `bot_username` is
what the user typed when connecting, never checked against `getMe`, so the deep link `https://t.me/<bot_username>`
waits for the state `ok` of §6 (the device's `getMe` accepted the token): while the state is any other, the section
shows the code with the text to send `/start <code>` to the bot, as without a username.
The status refreshes itself
while it is `unchecked`.
A username verified by `getMe` would need the status to carry it (a hub column next to
`bot_id`); that is left for later.
"Close" of an open link sends the cancel of §3 (best effort) before it returns to
the button.
The chat marks prompts that came
over Telegram "via Telegram" - only when the reader verified an agent as the prompt's author and its body names the
channel `telegram`; the `channel` field alone marks nothing, so a person cannot make a prompt of their own look as if
it came through Telegram.
Runner and web apply the same rule: the runner names Telegram only for a prompt the hub
reports as `via_agent`, the web only for a prompt whose verified author kind is `agent`.
The agent tool has the same steps as the commands
`agent-platform telegram status|connect|link|unlink|disconnect` (parity, `11-agent-access.md` §8.4); the user's agent (not the hosted orchestrator) runs
all five, `connect` too (owner rule of 2026-12-10: what the user can do on the platform, the user's own agent can do;
a step only a person can do is a bug).
The agent takes the token from its user in any way, also written in the chat,
and passes it on stdin - on a command line or as the `stdin` of the connector's `run` -, never as an argument; the
tool never prints it, never writes it to stderr or a log line.
The notice stays an explicit step: the agent passes
`--confirm-notice` only after its user agreed.
(Before 2026-12-10 the guide forbade an agent to take a token from the
chat and the connector refused `telegram connect` with `users_own_command`; both are removed.)
`telegram link` answers the code at once (a wait
before the answer would hold back the code the user must send); `telegram link --request <id> --wait N` follows the
request, and `--wait` without `--request` is refused before anything is sent (`wait_needs_request`).
`telegram disconnect` and `credentials delete telegram_bot` both delete the record (`DELETE
/v1/me/credentials/telegram_bot`); they stay two commands on purpose - `telegram disconnect` is the step of the
section "Telegram" and answers a missing record as done, `credentials delete` is the general command of every stored
credential kind (ADR-642 §6).

### 8. No added working permission
**Amended by [ADR-993](993-orchestrator-questions-as-telegram-polls.md) (2026-12-11):** the orchestrator may write a
question block into its own answer (built by `agent-platform telegram ask`, which calls nobody and is in
`relay.SESSION_ALLOWED`); the mirror shows it as a poll or as answer buttons.
It is still the session's own text that
the mirror sends: no tool that sends to Telegram is added.
**Amended by [ADR-912](912-orchestrator-reads-code-and-web-pages.md) (2026-12-10):** the profile `orchestrator` now
allows read-only lookups of code and web pages, and the guest no longer withholds `Read`, `Glob`, `Grep` and web search
from it; the Telegram channel itself still adds nothing, and the bridge recognizes the hosted orchestrator by the
profile name the hub sends (ADR-912 §4).
**Amended by [ADR-908](908-telegram-pictures-and-files-as-attachments.md) (2026-12-10, the owner's decision of
D-835-2):** `ORCHESTRATION_WRITES` and the runner's `relay_allowed` admit the two writes of a prompt's attachments
(upload a sealed chunk, commit the object), so the orchestrator can pass a Telegram picture or file on with
`--attach`; `--file` stays refused in session mode, and the channel adds no other right.

The profile `orchestrator` (no operation type), `ORCHESTRATION_WRITES`, the runner's `relay_allowed`, the tools the
guest withholds and `relay.SESSION_ALLOWED` are unchanged.
`telegram-prompt --session` is a command line of the guest
like `pair --session`, never a command the model can run through the MCP server.
The orchestrator has no tool to send
to Telegram: the mirror is the runner's, of text the session wrote anyway.
Connecting a bot, linking or removing an
account and disconnecting the bot are the user's steps in the web or the steps of the user's own agent (§7); the
orchestrator can do none of them.
The one step at Telegram itself is `/start <code>` from the Telegram account to link
(§3): Telegram names the bot only the account that sent it.

### 9. Retention
Telegram messages become ordinary task events with the task's retention; the runner tables hold IDs, offsets and
counters only.
Telegram keeps its own copy of the chat under its own terms (§5).

### 10. The bot serves the user's hosted orchestrator
A user holds exactly one hosted orchestrator ([ADR-763](763-one-hosted-orchestrator-per-user.md)).
The bot is one per
user and serves the hosted orchestrator `GET /v1/me/orchestrator` names as `orchestrator` (`THE_ONE_ORDER`: also when
its task is closed - a Telegram text then gets the fixed "not running" text; `hub.hosted_orchestrator_task` holds one
row per user, `0097_hosted_orchestrator_one_per_user`, and the order decides only for a row only the table of
`0053_hosted_orchestrator` names, ADR-763 §4), whose newest main session with a device runs the bot there (`agents.hosted.channel`,
which reads the same row).
When the hub names another session or device (the session moved, or another row became the
one named), the former device asks the hub every 30 seconds while it is refused and serves again once the hub takes its
status (§4).
This ADR adds no limit of orchestrators made by hand and changes no rule of agents.

A link (§3) while the hosted orchestrator is not running, connecting or paused on an execution device is refused by
the agent tool as `no_device` with the reason `no_orchestrator`, not with the existing reason `session_not_running`:
the two name different steps.
`session_not_running` is for a named session that the agent tool itself starts again
(`agent-platform task prompt`); the hosted orchestrator is started only from the person's browser
([ADR-082](082-agent-own-identity.md) §6.4), so `no_orchestrator` sends the person to the page Orchestrator instead of
naming a command an agent alone cannot carry out.

### 11. Formatting and "typing…" (amendment of 2026-12-10)
The owner, 2026-12-10: the Telegram chat must show "typing…" („schreibt …") for as long as the orchestrator works on a
turn, and the answers must not show the orchestrator's Markdown literally; the bridge follows how the established
open-source Telegram agent bridges do it, OpenClaw (`extensions/telegram`) and nanobot (`nanobot/channels/telegram`),
both under the MIT License, whose notices `telegram/markup.py` keeps for the code adapted from them.

- **Formatting** (`telegram.markup`): every assistant text is rendered from Markdown to Telegram HTML (`parse_mode`
  `HTML`): code first and kept out of every other rule (fenced blocks with their language as OpenClaw, inline code),
  tables as aligned text in `<pre>` (nanobot), then everything escaped (`&`, `<`, `>`), then headings (bold, nanobot),
  quotes (`<blockquote>`, OpenClaw), links (only `http`, `https`, `tg`, `mailto`, `tel`, as OpenClaw; any other target
  keeps its label), bold, italic (not inside a word), strikethrough and list items (`•`, indentation kept).
  The
  orchestrator's text never becomes a tag of its own.
- **Parts**: cut as before (4096 UTF-16 units, preferably at a blank line, a line break, a space), never inside a
  fenced code block (closed at the end of a part and opened again with the same fence line, nanobot) and never inside a
  tag: a part whose HTML is over the bound is cut again, smaller (nanobot).
  The parts depend on the text alone, so the
  stored count of parts sent stays valid; a message whose parts went out partly before the runner changed to this
  rendering may get the rest cut at other places.
- **As written when Telegram cannot parse it** (the owner's order of 2026-12-10, as OpenClaw's
  `withTelegramPlainFallback` and nanobot's `_send_text` do): when Telegram refuses a part's HTML with `400` "can't
  parse entities" (OpenClaw's `PARSE_ERR_RE`), the same part goes at once as written, without a parse mode; every other
  answer is handled as in §6.
  This is no choice between alternatives of the device's own (ADR-820): the content and the
  chat are the same, only Telegram's representation of it; it is inventory item TG-14, which moves with the mirror
  (WP-34).
- **Link previews stay off** (open decision of the owner): OpenClaw and nanobot leave them on, but with them
  Telegram's servers fetch every address of an answer, also a pre-signed or otherwise private one; they are not part
  of the order of 2026-12-10.
- **"typing…"**: while the served main session works on a turn (`prompt_delivering` or `working`: thinking, tools,
  subagents - any turn, also one the web started or the orchestrator began on its own), the mirror's pass sends
  `sendChatAction` `typing` to every linked chat after the messages it sent (at once after a pass that delivered one,
  since a message ends the indicator), and renews it before Telegram stops
  showing it (Telegram shows it for at most five seconds, `TYPING_SHOWN_S`, a fact of the protocol; with the mirror's
  pass every 2 s that is every 4 s, the interval of OpenClaw and nanobot).
  It reads the session's local state the pass
  reads anyway: no hub request is added.
  It stops with the turn, with the row no longer served or its record not
  confirmed, and when the device stops serving the owner; Telegram ends the indicator within five seconds, or at once
  with the next message.
  The bot's pause after a `429` sends none, a `429` sets the pause as every other call, a `401`
  sets `token_revoked` as for a message, any other failure is logged by its kind only and the next renewal tries
  again.
  A chat action carries no text; the times live in the daemon's memory.
- No hub contract, migration or record changes, and no added working permission (§8): the client's methods grow by
  `sendChatAction` only.

### 12. Commands, receipts and reply context (amendment of 2026-12-10)
The owner, 2026-12-10: the whole Telegram user experience of OpenClaw and nanobot is taken over, feature by feature,
where no rule of the platform stands against it; what a rule stands against is an open decision of the owner (the
inventory of pull request #907).
This section takes over the parts that need no new right and no hub change:

- **Command menu** (`setMyCommands`, `texts.COMMANDS`): `/status` and `/help`, for every language and in German, set by
  the device that serves the owner after the hub took its status (§4), once per record version and start of the
  owner's bridge; a failure is logged by its kind and not repeated for that version, except the bot's pause: while it
  holds, and after a `429` (which sets it), the menu is not taken as set and the first pass after the pause sets it; a
  `401` is `token_revoked`.
  `/start` is not listed: it carries the link code (§3).
- **`/help` and `/status`** of a linked account, alone (`/help@<bot>` only for the record's username, as `/start`): a
  fixed text in English and German, never a prompt; `/status` names the state of the orchestrator's session as the
  serving device holds it - working on a turn, waiting for a message, paused (a message wakes it when it can be resumed), starting, or
  not running (the fixed text of §6); for a paused or running session without an orchestrator row on the device, or
  with a row whose keys are only registered, it asks the hub once and answers the text a message would get where
  waiting cannot connect its orchestrator - not connected, or waiting for the approval -, and for a main session
  waiting in its terminal the first-message text of §6 (§4, amendments of 2026-12-11).
  A session paused while its organization has no credit left gets the text of a message then (`texts.NO_CREDIT`, §6).
  With more text, or addressed to another bot, they are prompts like any text.
  Strangers stay refused silently (§6).
- **Receipt** (nanobot's `react_emoji`): a prompt or voice message, and since ADR-908 a picture or a file, the
  orchestrator took (`accepted`) gets the reaction
  👀 on its message (`setMessageReaction`).
  When the mirror delivers a message to that chat (not one blocked or failed), the reactions of the
  messages marked until then are owed to come off, and every pass of the mirror takes off what is owed - also after a
  pass the bot's pause or a `429` ended, at the first pass after it.
  Best effort: a failure is logged by its kind and
  not repeated, a `401` of taking one off is `token_revoked` (it stays owed for the next token); the marks live in the
  daemon's memory, so after a restart a mark that was not taken off stays on its message.
  A group's prompt of
  ADR-911 §2 puts it on every message of the group, the first one first.
- **Reply context** (nanobot's `_extract_reply_context`, OpenClaw's quoted context): a text prompt that replies to a message
  (not the caption of a picture or a file, ADR-908) carries the part the person quoted, else that message's text or caption, in one line `[Reply to …: …]` before its
  text (line breaks made spaces, cut at 4096 characters; `[Reply to the orchestrator: …]` for the bot's message,
  `[Reply to the bridge: …]` for one of the bridge's fixed texts, those of §6 and of this section).
  A reply to a forwarded message (`forward_origin`)
  carries no context: another person wrote it, and §1 keeps it out.
  So nothing of another person reaches the
  orchestrator outside the marked blocks of ADR-911.
  An own text in a group of ADR-911 §2 keeps its line before it.
- The client's methods grow by `setMessageReaction` and `setMyCommands`; no hub contract, migration or record
  changes, and no added working permission (§8).

## Security

- **Zero knowledge kept.**
  The hub sees the kind `telegram_bot` with the record's metadata, the plaintext `bot_id`, the
  state and its counters, and the device request kind `telegram.link` (`04-crypto.md` §7) – never the token, an
  account, a chat ID, a code, a code hash or a text.
  Texts travel inside sealed `prompt` and session events as before.
- **A token given to the user's own agent** (since 2026-12-10, §7): the tool takes it only on stdin and never prints or
  logs it, but a token the user writes into the chat of their own agent is part of that conversation and reaches the
  agent's model provider - residual risk by the user's choice ([KONZEPT E-69](../KONZEPT.md#e-69), amendment of 2026-12-10).
  A token
  disclosed that way is revoked and replaced at @BotFather (`/revoke`), then connected again; the linked accounts stay.
- **Authorization** is the explicit link of a numeric Telegram account by a one-time code that only the signed-in user
  sees, compared on the device in constant time, at most 5 attempts per Telegram account and 10 minutes.
  A message of
  any other account is
  dropped without an answer.
- **The prompt is the user's.** It is signed by the user's own agent inside the orchestrator's session, so every reader
  checks it as every prompt (E1–E6), and it is marked as coming over Telegram in the sealed body and in the sender line.
- **Residual risks, stated.**
  Whoever controls a linked Telegram account can instruct the orchestrator as the user
  and reads every answer the orchestrator writes from then on (each is mirrored to every linked chat); the user
  removes the account in the web.
  Telegram sees the texts in clear; the user is told and confirms.
  A leaked
  token lets its holder read the bot's updates and write into the linked chats until the user revokes it at BotFather;
  the device reports `conflict` when another consumer polls and `token_revoked` after the revocation.
  A text may
  reach the conversation twice after a hand-over of the update (whatever its outcome) whose offset Telegram had not
  yet confirmed, then either a new token of the same bot and a move to another device, or on the same device a record
  of another bot in between and then the first bot again with a new token (§4).
- **Claims on a bot.**
  The hub cannot check who owns a bot, so a bot's claim waits for the serving device's `getMe`
  with the claimant's token (§2): a user who names another person's bot ID without its token never blocks the owner,
  and a failed check (`401`, another bot) releases the claim.
  The remaining window: until the claimant's device
  confirmed or refused the token, two users may hold an unconfirmed row of one bot, and of two users who both hold a
  bot's real token the first confirmed claim wins (the other's report `ok` is `409 id_conflict` (`bot_in_use`)).
  A device that reports
  `ok` for a token it never checked is outside this rule: a device acts for its operator, as for every status it
  reports.
  A claim is not released when the claimant's orchestrator stops running (its device then takes no new
  claim, but the held one stays): only the claimant's disconnect
  (the record deleted, also with a released orphaned registration), a record of another bot, or a failed check
  (`token_revoked`, `mismatch`) releases it.
  Another user who holds the same bot's real token resolves it at Telegram:
  a new token from @BotFather (`/revoke`) makes the claimant's token fail its next check, which releases the claim,
  and the new token is then connected (until then `bot_in_use`).

## What this amends

- [ADR-098](098-working-modes.md) §5 (`notifications`: content-free messages, a reply never becomes an instruction) and
  its rejected alternative "Replies by mail or Telegram as instructions" both stay for the mode `notifications` and for
  mail.
  The one exception is the hosted orchestrator's explicitly linked Telegram accounts: their texts become prompts
  signed by the user's agent, and the orchestrator's texts reach their chats - pending the owner's E-57 decision
  (below).
- [ADR-083](083-who-speaks-in-a-shared-session.md) §1: the sender line of a Telegram text names the channel instead
  of "through their agent" (`speaker.VIA_TELEGRAM`: only with the hub's report that the user's agent sent it and a
  signed body that names `"channel": "telegram"`; an amendment note there).
- [ADR-320](320-hosted-orchestrator.md) §3: the orchestrator asks the user in its own chat; that chat is now also
  mirrored to the user's linked Telegram chats.
  Its profile, operations, tools and routes are unchanged.
- [ADR-082](082-agent-own-identity.md) §9.14: the agent tool's `credentials.read_record` admits, for the kind
  `telegram_bot` only, a device entitled to the user's `CK` as author (the device that links a Telegram account
  writes that record's next version, §3); every other kind keeps the rule of §9.14 (its addendum names this).
- [ADR-642](642-every-view-in-one-place.md) §2 and §6: the page "Connections" also holds the section "Telegram"
  (§7), the one place of the user's bot, and the register of stored credentials names the `telegram_bot` record with
  a link to that section instead of "delete" (an amendment note in each).
- [ADR-524](524-cloudflare-pages-deployments-by-the-platform.md) §2: a `CK` rotation carries up to nine records now,
  with the kind `telegram_bot` (a note there).
- [ADR-640](640-business-agent.md): its status line, the table of what exists and §7 name the Telegram
  channel, pending the owner's E-57 decision.
- [ADR-538](538-a-runner-is-only-hardware.md): not amended by this ADR; see "Deviation from E-62 / ADR-538 (open owner
  decision)".
  ADR-538 itself was amended on 2026-12-15 (pull request #1320) with the bridge's package step (a §2 row and an entry in P4), decision A.
- [E-57](../KONZEPT.md#e-57): E-57 not amended; it calls the business agent's daily mail the only written exception
  to content-free messages to persons outside the platform, while the Telegram channel carries content of the user's
  own conversation; open for the owner, recorded under
  [Offene Abweichungen](../KONZEPT.md#d-offen) (row E-57).

## Consequences

- Hub: credential kind `telegram_bot` (one per user, `bot_id` mirror), `hub.telegram_bot_use`, device request kind
  `telegram.link`, `PUT /v1/device/telegram/{owner}`, `GET /v1/me/telegram`; hub migration `0099_telegram_bot`.
- Contracts: the record body, the optional `channel` of the `prompt` body, the device request, the status routes.
- Runner: the Telegram client (`getMe`, `getUpdates`, `sendMessage` and `deleteWebhook` only - the last one only to
  remove a webhook set elsewhere, §6 -, closed error kinds; since [ADR-835](835-telegram-voice-messages-and-files.md)
  also `getFile` and the download of a linked account's voice message, whose audio the device carries in memory, for the
  one hand-over only, to the orchestrator's guest, which transcribes it offline; since
  [ADR-908](908-telegram-pictures-and-files-as-attachments.md) also of its pictures and files, whose bytes go the same
  way to the guest, which attaches them to the prompt; since §11 and §12 also
  `sendChatAction`, `setMessageReaction` and `setMyCommands`) and the bridge (a
  reconcile step, the link, the inbound and the mirror; runner migration `0077_telegram`).
- Guest and agent tool: the route `.../orchestrator/telegram` and the command `telegram-prompt --session`.
- Runner prompts: the sender line `VIA_TELEGRAM`.
- Web: the settings section "Telegram" and the mark "via Telegram".
- Rollout: hub first.
  The guest's new route is the guest change `ADR-706` (`src/agent_guest/contract_changes`): the
  runner hands a Telegram text only to a guest with it and keeps the update for a session on an older golden.
  An
  older runner ignores the record and the request kind (no bridge; the web shows the status
  `unchecked`).
  The `prompt` body is a closed object in the contracts, but readers judge it differently: an older web
  client checks no prompt body against its schema (`core/store/reader.ts`: "the body schema is the kind's business")
  and shows such a prompt as an ordinary prompt with its text, only without the mark "via Telegram"; an older runner
  delivers it as an ordinary prompt of the user's agent (sender line `VIA_AGENT`, without the Telegram wording).
  The
  prompt
  is written only by the bridge on a current device for a session on that same device, so the readers that matter are
  current; web clients take the new build at the next load.
- Rollback: the migration is additive; an older hub refuses the `bot_id` field and the new routes, the table and the
  records stay unused.

## Alternatives considered

- **A webhook to the hub**: the text would arrive at the hub in plaintext, which ADR-098 refused for GitHub webhooks
  for the same reason; the runner has no inbound port.
  Long polling from the executing device instead.
- **A prompt authored by the runner**: a device never authors a prompt (`E3_prompt_by_device`), and the sender would
  be a device, not the user.
  The user's agent in the session signs it.
- **A send tool or operation for the orchestrator**: it would add a working permission the concept forbids; the mirror
  of the session's own text needs none.
- **The token in the session VM**: the session and its VM hold no access of the user's own (E-08, ADR-098 §7: never
  in a session or VM); where the token is opened instead is the deviation named in "Deviation from E-62 / ADR-538"
  (the runner device today; the central executor, where ADR-538 already places it, once it exists and the owner's
  decision adds its package step).
- **Reusing `src/agent_cli/telegram_act.py`**: a local, environment-configured status post of the legacy tool, a
  different job; nothing of it fits a sealed per-user record or a conversation.

## Follow-up
Step 2 – voice messages (transcribed) and files from Telegram, answers still text – is decided and built separately:
[ADR-835](835-telegram-voice-messages-and-files.md) (voice messages) and
[ADR-908](908-telegram-pictures-and-files-as-attachments.md) (files: the owner decided D-835-2 on 2026-12-10).
Since
ADR-835 a voice message of a linked account is a prompt (its transcript); since ADR-908 a document, a photo or an audio
file is a prompt with the file attached, which the orchestrator passes on to the tasks it creates (a guest without that
change still answers the fixed text that files are not accepted yet), and the text-only answer of §1 names text and
voice messages, pictures and files.

## Deviation from E-62 / ADR-538 (open owner decision)
Decided 2026-12-15: variant A below, decided by the orchestrator under the owner's mandate of that day (finish every open pull request, decide alone), reversible by the owner; ADR-538 §2 and §7 step 5 hold the package step (pull request #1320), and the move of the live bot token is left out of P4.
E-62 and [ADR-538](538-a-runner-is-only-hardware.md) make a runner only hardware: credentials of users are opened and
used only by the central executor, never on a runner device.
The Telegram bridge of this ADR does not follow that yet:
it opens the `telegram_bot` record, calls the Bot API with its token and seals and writes record versions on the runner
device that serves the hosted orchestrator (`src/agent_runner/telegram/bot.py` `opened`, `client.py` (every Bot API
call with the token), `bridge.py` `_checked_bot` and the poller, `linking.py` `add_account`), and it handles the texts in plaintext there: it hands the guest the
Telegram text of a linked account (`inbound.py` `_hand_over`, `POST /v1/sessions/{id}/orchestrator/telegram`), and the
mirror reads the assistant texts from the session's drafts in `sync.outbox` and sends them (`mirror.py`).
Since
[ADR-835](835-telegram-voice-messages-and-files.md) it also calls `getFile` and downloads a linked account's voice
message with the token (`client.py` `get_file`, `download`; `media.py` `fetch`) and carries the audio, in memory for
that hand-over only, to the guest of the orchestrator's VM, which transcribes it (`inbound.py` `_audio`, `POST
/v1/sessions/{id}/orchestrator/telegram/voice`); since [ADR-908](908-telegram-pictures-and-files-as-attachments.md)
the same for a picture or a file, whose bytes go to the guest for the tool to attach (`POST
/v1/sessions/{id}/orchestrator/telegram/file`).
The code of the central
executor of ADR-538 exists since its step P2 (`src/agent_runner/central`: the logins, the checks, the measurement and
the renewal of subscriptions), but it is not deployed yet (D-538-2, decided 2026-12-12 and changed by the owner on 2026-12-16, places it on the hub host), and the bridge has not moved to it: no step of ADR-538 has built that move, so the
bridge has nowhere else to run today.

- Target: ADR-538 already places the bridge, its token and the device request `telegram.link` at the central
  executor: every function that holds or opens a credential moves there (its Summary; its lists are examples), a
  runner device "holds no … credential record" and "opens no credential, calls no provider with a credential" (§1),
  and the hub routes every operation "and every device request of that kind" to a central executor (§4).
  What ADR-538
  does not name yet is only their package step - a row of its §2 and an entry in P4 -, which the owner's decision
  adds; the runner then holds no token.
  P0 applies as well ("nothing new is moved onto a runner device"), and the
  deviation ends at the latest with P6: the strip removes the credential cache, through which the bridge reads the
  record (`credentials.cache`), and the scope keys of the scopes `cred` and `platform` from every runner device of the
  platform (§6).
  The session texts the runner reads here (the prompt it hands the guest, the assistant texts the mirror
  reads from `sync.outbox`) are already covered by ADR-538 §4a and its package P7: after P7 the runner process reads or
  seals no session content, and the list of §4a is an inventory, not a definition (who seals them then is open
  decision D-538-3); until P7 the runner holds these texts like any session content it carries.
  This ADR does not
  amend ADR-538.
- Until the owner decides, this is an open deviation, not a granted exception.
  The options before the owner: A - grant
  a named, open deviation for the Telegram bridge until the central executor runs it, at the latest until P6 of
  ADR-538, and add its package step (a §2 row and an entry in P4) to ADR-538; B - hold back polling, sending
  and linking until the central executor exists and ship only the parts without the token.
- Decided on 2026-12-15: A (the decision line at the top of this section).

## Deviation from DESIGN.md
None beyond ADR-001.
DESIGN.md §3 rejects Telegram as the ping transport of the legacy tool; this ADR builds no ping
transport.
The deviation from E-62 / ADR-538 is named in its own section above.
