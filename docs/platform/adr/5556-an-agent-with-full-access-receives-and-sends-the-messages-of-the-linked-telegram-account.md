# ADR-5556: An agent with full access receives and sends the messages of the linked Telegram account

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, D12, on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md) and [ADR-5431](5431-a-device-serves-the-consents-and-the-process-profile-of-an-agent-with-full-access.md)).
It amends [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) section 1.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-76](../KONZEPT.md#e-76), [E-46](../KONZEPT.md#e-46)
- Deviates from DESIGN.md: no
- Summary: The device that serves a person's Telegram channel hands every message of a linked account to the person's locally connected agents with full access as well, and sends a text of such an agent to the linked chats.
  Each message is sealed to the agent's own key, so the hub carries what it cannot open.
  The device decides from the log it verified itself, and the hub decides again before it stores or serves anything.

(Numbered after its pull request, `adr/README.md`.)

## The rule

An agent to which its person gave full access can do on the platform what the person can, with exactly the person's rights.
The person reads the messages of the linked Telegram account and writes to the linked chats.
So does the person's agent with full access, whether it is the hosted orchestrator or an agent connected on the person's own computer.

## Decision

### 1. One channel, one rule for both ways

- The bridge of ADR-706 stays the one place that takes a message from Telegram: the device of the newest main session of the person's hosted orchestrator.
  The hand-over to the hosted orchestrator, its conversation and its mirror are unchanged.
- After the bridge took a message (a text, a group of forwarded messages, a voice message, a picture or a file), the same step offers it to the local agents (`agent_runner.telegram.agentinbox.offer`).
  Nothing is polled twice and no second bot, token or link exists.
- The decision who is an agent with full access is the one of ADR-5431 section 1 on the device (`requests.service.full_agent_of`) and the one of ADR-4880 at the hub (`agents.fullaccess`).
  Neither side has a rule of its own for Telegram.

### 2. Receiving: sealed to the agent's own key

- The device seals one envelope per message and agent: the form of a device response with the kind `telegram.inbox`, sealed to the X25519 key of that agent and signed with the device key (`contracts/common.json` `telegram_inbox_envelope`).
  Its plaintext is `contracts/requests/telegram.inbox.message.json`: `kind`, `text`, `truncated`, `chat_id`, `user_id`, `date`.
- The recipients are the agents that the device's own verified log of the person's private organization proves to be active agents of the person with the kind of access `full`, at most 16, oldest first.
  No word of the hub names a recipient; a log that proves no kind proves nobody.
- The device hands the envelopes to the hub with `POST /v1/device/telegram/{owner}/inbox`, at most 50 per request.
  The hub takes them only from the device and session that serve the person's channel (`403 device_not_assigned` otherwise), checks the device's signature and the header, and stores each envelope as text in `hub.telegram_inbox`.
  It holds no key that opens an envelope and never reads, logs, audits or notifies a text.
- The hub decides again inside that transaction: it stores a message only for an agent that is an active local agent of the person with full access now (`fullaccess.still_full`, which holds the agent's row until the commit).
  A message for any other agent is dropped and counted (`dropped`); one stored before under the same agent and event is `known`.
- The agent reads its envelopes with `GET /v1/me/telegram/inbox` in pages (`after`, `limit`, `next`).
  The hub answers only the agent that signed the request, after `fullaccess.require_active_full` in the same transaction.
- The tool (`agent-platform telegram inbox`) verifies each envelope against the key of the device in the agent's verified log and opens it with the agent's own key.
  An envelope that does not verify, names another agent, device, kind or event, or holds an entry of another form is listed as `unverifiable` and never shown as a message.

### 3. An entry for every message

- An entry with its kind is written for every message the bridge takes: `text`, `voice` or `file`.
- `text` is the text of a text message or of a group of forwarded messages, the transcript of a voice message when the device has one at the hand-over, and the caption of a picture or a file.
  It is null for a voice message without a transcript and for a picture or file without a caption, so the agent still learns that something came, from whom and when.
- A text above 32 000 characters is cut and marked `truncated`.

### 4. Sending

- The device request `telegram.message {text}` asks the serving device to send one text of 1 to 16 000 characters through the person's bot to every linked chat (`agent_runner.telegram.outbox`).
  The answer is `sent` with the counts `chats` and `failed`, or `failed` with a code of the closed list.
- The hub stores the request for the person and for the person's agent with full access, decided in the transaction that stores it by the principal that signed the HTTP request, and only for the serving device (`403 device_not_assigned`).
- The device serves the person's own request and that of an agent its own verified log proves (`Flow.full_agent`); every other sender gets `failed` `forbidden`.
  Right before it sends, it asks the hub whether it still serves the request (`Flow.confirm`, ADR-4880 section 8): a request the hub no longer serves ends `failed` `forbidden`.
- The text goes out with the bot's ordinary rendering, as an answer of the hosted orchestrator does.

### 5. No serving device is said as that

- While the person has no bot or no device serves the channel, nothing can carry a message.
  That is no refusal and no loss of a right.
- `GET /v1/me/telegram/inbox` answers `channel.state` `served`, `no_bot` or `no_device` with every page, so an empty list always has its reason.
  The tool prints the state with a `next_step` and ends without an error.
- `telegram.message` without a serving device is `409 conflict` with the reason `no_orchestrator`; the tool answers `no_device` with the next step, and `not_found` with `no_telegram_bot` without a bot.
- A hub that gives no answer is said as that on both sides: a hand-over waits on the device and goes out with the next one (at most 200 wait; `inbox_unreachable` in the journal), and a send ends `failed` `upstream_unreachable`.
  Neither is ever reported as `forbidden`.

### 6. How long the hub keeps a message

- A row goes seven days after the hub stored it (the job `telegram.inbox_expire`, at most 500 rows a pass).
- All rows of an agent go in the transaction that revokes the agent (`agent_hub.agents.inboxend`), so a revoked agent's messages do not outlive its access.
- `hub.row_history` keeps what a removed row was without its envelope: the agent, the person, the device and the time.
- The table is not part of a backup: it holds only what is on its way to an agent.

### 7. Who gains nothing

- The agent of a session and a subagent: the device's log names no full access for them, the hub's check refuses them (`403 forbidden`), and the tool has neither command for them.
- Another person's agent: its full access counts for its own person alone; it reads its own inbox and reaches its own person's channel.
- A revoked agent: `401 key_revoked` at the signature, no new message stored, its stored ones removed with the revocation, its open requests ended.
- An event the device cannot attribute to a linked account is not taken by the bridge at all (ADR-706), so it is never offered.
- An altered or repeated envelope: the signature covers header and ciphertext, the header names the agent, the device, the kind and the event, and the hub stores each event once per agent.
- An altered or repeated `telegram.message`: signed and sealed as every device request, stored once.

### 8. The record and the notice

- Audit `telegram.inbox` with the event (`stored`, `expired`, `revoked`), the agent and the count of messages; audit `read.me.telegram_inbox` for the read; the audit row of the device request names the agent and the person.
- The person is told at once: `agent.account_change` with `agent_act:<agent>:telegram_inbox:<device>` for the first message the hub stores for an agent while it holds none for it, and with `device_request:<agent>:<device>` for a `telegram.message` of the agent.
- The device's journal names the owner, the counts and the outcome (`inbox_stored`, `inbox_dropped`, `inbox_unreachable`, `inbox_refused`, `inbox_failed`; `message sent`, `message refused`, `message failed`).
- No text of a message is in a log line, an audit row, a notification or an error, on the hub, the device or the tool; `telegram send` reads its text from standard input only.

## Open work

- Carrying the content of a voice message, a picture or a file to a local agent is not built: the entry names the kind, the sender, the time and the caption or transcript.
  The hosted orchestrator gets the file into its workspace (ADR-706); the same for a local agent needs a sealed transfer of its own.
- An agent whose certificate names no kind of access is proven by no log (ADR-4880 section 6) and receives nothing until a certificate that names the kind is issued for it.
- A local agent reads the inbox when it asks; nothing wakes it.

## Consequences

- No feature switch and no setting: the behaviour is on wherever this state runs.
- `runner_raises/ADR-5556.json`, kind `rule`: the hub's minimum runner version does not follow.
  A runner of an earlier state answers `telegram.message` with `failed` `upstream_error` and hands over no message.
- Hub migration `20270102014348_telegram_inbox`: the table `hub.telegram_inbox` and the request kind `telegram.message`; additive.
- Both new routes have the default maximum of 500 ms in the list of the response times.
- A person with two private organizations on one device gets no agent served there (ADR-5431, Consequences).

## Tests

- `tests/platform/hub/telegram/test_agent_inbox.py`: the hub stores only what the serving device signed, for an active local agent with full access; it serves each agent its own envelopes, which only the agent's key opens; an agent of a session, a subagent, another person's agent and a revoked agent get nothing; seven days and the revocation remove the rows; `channel` and `no_orchestrator`;
  no text in audit, notification or log; the notice.
- `tests/platform/runner/telegram/test_agent_messages.py`: the device's decision for the hand-over and the send, for every kind of sender; an unanswered hub is never a refusal; the bounds; no text in the journal.
- `tests/platform/runner/telegram/test_agent_messages_store.py`: a message from Telegram's update to the stored envelope and a `telegram.message` from the stored request to Telegram's `sendMessage`, with the device's real store and request service.
- `tests/platform/tool/test_telegram_msg.py`: the tool verifies and opens the envelopes, lists what does not verify, says a missing bot or device with its next step, and sends from standard input.
