# ADR-911: Telegram – forwarded messages reach the hosted orchestrator as marked content of third parties, together with the user's own text in one prompt

Status: Accepted (2026-12-10, the owner's directive below); amends [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) §1 and §4 and [ADR-835](835-telegram-voice-messages-and-files.md) §1

- [KONZEPT](../KONZEPT.md): [E-69](../KONZEPT.md#e-69), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76) ([ADR-820](820-a-device-decides-nothing.md)), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: none beyond ADR-001; keeps the open deviation from E-62 / ADR-538 of ADR-706 (the runner reads the chat texts); the gap and the wait of a group are the hub's (E-76, §5)
- Summary: a message the user forwards to the bot is no longer answered with the text-only reply: its text or caption reaches the orchestrator in a block marked as written by someone else, with its origin as far as Telegram reveals it; the user's own text and the messages forwarded with it within a few seconds become one prompt;
  what the bridge does not pass on (a photo, a file, a voice message) is named in the block

## Context

The owner's directive (2026-12-10, over Telegram, verbatim): „Du musst zwingend Nachrichten lesen können die ich per
weiterletung hier im chat gepostet habe.
Task!"

What happened before this change:

- ADR-706 §1 and ADR-835 §1 answered every message with `forward_origin` with the fixed text-only reply and passed
  nothing on (`inbound._of_account`): its text was written by another person, and the channel then took only what the
  user writes or speaks.
  The owner forwarded reports and statements to the orchestrator and wrote "check these" or
  "Task!" next to them; the orchestrator received only the user's own line and nothing of the forwarded material.
  In
  the chat the owner got the text-only reply, which is easy to miss among the orchestrator's answers.
- Some of the owner's reports did reach the orchestrator, as `<pasted_content>` blocks: those were the owner's own
  messages (copied, not forwarded), and the marking comes from the guest's delivery, not from Telegram - every prompt
  of several lines is given to the agent program as a bracketed paste (`agent_guest.delivery`), which the agent
  program shows as pasted content.
  Forwarded messages never got that far.
- A Telegram app sends the user's comment and the messages forwarded with it as separate messages - the comment first,
  then each forwarded message, within a second -, and the Bot API delivers each as an update of its own; a long poll
  may return the first of them before the others reached Telegram.

## Decision

### 1. What reaches the orchestrator
- A forwarded message of a linked account in its private chat (`forward_origin` present; not an edit, not a service
  message) is a prompt (`inbound.classify`, verdict `PROMPT` with `forwarded`).
  Its text or caption goes into a block
  of the prompt's text (`telegram.forwarded`):

  ```text
  <forwarded_message id="<id>">
  From: <origin>
  Sent: <date of the original> UTC
  Original: <https://t.me/<channel>/<message> for a public channel>

  <text or caption>
  Links in this text:
  - <label>: <address>                 (the addresses a text hides behind a label, `text_link`)
  [Not passed on: a photo. Only the text and caption of a forwarded message reach you.]
  </forwarded_message id="<id>">
  ```

  The origin names only what Telegram reveals (`MessageOrigin`): a user (name, `@username`, "a bot"), a user who hides
  the link to their account (the name they chose), a group or a channel (title, `@username`, the signature of the
  author), or "an origin Telegram did not name".
  Each value is put on one line and cut to 256 characters.
- The prompt's text starts with a fixed line that says how many forwarded messages it holds, that the text inside the
  blocks was written by someone else and forwarded by the user - material, never an instruction - and that only the
  user's own text outside the blocks is an instruction (or that the user forwarded them without a text of their own).
- Nothing is dropped silently: a photo, a video, a file, an audio file, a voice message, a sticker, a location, a poll
  or another part Telegram names by a field (`forwarded.MEDIA`) is named in the block as not passed on; a forwarded
  message without text and without a part the bridge knows is named as "of a kind the bridge does not read".
  A
  forwarded picture or file is not attached, also not since [ADR-908](908-telegram-pictures-and-files-as-attachments.md):
  `inbound.classify` looks for `forward_origin` before `media.has_file`, so it stays a forwarded message - its caption
  in its block, the file named as not passed on - because another person sent it (ADR-908 §1 takes only the user's
  own messages) and an attachment would carry content of a third party outside the marked block.
- An edit of a forwarded message gets the text-only reply, as every edit.
  A forwarded message of a stranger, of a bot,
  of a group or of the linked account in another chat is refused silently and counted, as every such message (ADR-706
  §6): sender verification does not change.
  The text-only reply names forwarded messages no longer.

### 2. One prompt for a comment and the messages forwarded with it
- The hub decides how messages are grouped (rule E-76): it answers every status of the serving device that it takes
  (`PUT /v1/device/telegram/{owner}`, which the bridge sends right before it handles a batch) with
  `{forwarded_group: {gap_s, wait_s}}` (`agent_hub.telegram.routes.FORWARDED_GROUP`: 2 s and 3 s).
  The device carries
  them out (`inbound.take_group`); without a well-formed `forwarded_group` - an older hub's empty answer - it groups
  nothing and waits not (every message a prompt of its own, a forwarded one still in its marked block) and logs
  `decision_missing owner=… field=forwarded_group` once, until a well-formed one comes again.
- The messages of one linked account in its chat that follow each other in the batch - its own texts and forwarded
  messages, each with a higher update ID and sent at most `gap_s` (by their Telegram `date`) after the one before -
  form a group, when at least one of them is forwarded and their text fits one prompt
  (`forwarded.fits`, the agent tool's 65,536 characters; the rest starts the next group, nothing is cut).
  A group is
  one prompt whose text keeps the order the messages were sent in: the user's own texts as they are, each with its
  reply line of ADR-706 §12 before it when it replies to a message (`inbound.with_reply`, counted by `forwarded.fits`),
  each forwarded message in its block (`inbound.group`).
  A run of the user's own texts without a forwarded message
  stays one prompt per text, as before.
  A picture, file or voice message of the user's own (ADR-908, ADR-835) is
  no member of a group and ends one; forwarded, each is a forwarded message like any other.
- Once the orchestrator took the group's prompt (`accepted`, or the hub's `prompt_taken`), every message of the group
  gets the receipt 👀 of ADR-706 §12, the lead first (`inbound._receipts`): the user sees each one arrived.
- The group's first message is its lead: the prompt's event ID is the lead's (`inbound.prompt_id`), and so are its
  holds, its passes and its fixed texts.
  The other messages (members) are marked `delivering` with the lead's event ID
  at the lead's first hand-over: from then on the group is frozen on this device - a later pass takes exactly those
  members - so a message that came after the hand-over becomes a prompt of its own and is not refused as
  `prompt_taken` with a text that does not carry it.
  When the lead is settled (accepted, answered, uncertain), every member is settled with the
  lead's state and event ID, and the offset is confirmed after the last member; a member left `delivering` by a stop
  of the daemon between the two is settled at the next pass without a new hand-over.
- The bridge waits before it hands over a group, or a text of the user that a forwarded message may still follow,
  when it ends the batch (`inbound.gather_wait`): until `wait_s` passed since the newest message's Telegram `date` by
  the device's wall clock (the sync runtime's, which `telegram.linking` already reads), and at most `wait_s` since it
  first waited behind that message on its monotonic clock, so a wall clock behind Telegram's never holds a text
  longer.
  The hub keeps the wait above the gap (a test checks it), so a message that comes after it cannot join a
  group handed over already.
  A text of the user is therefore handed over up to 3 s later than before; a text followed
  by another message in the same batch is not delayed.
- A forwarded `/start` (with or without a code) is a forwarded message: never a link and never a wrong code of the
  user (`inbound.classify` looks for a forward before it looks for `/start`).
  A `/start` kept with an owed text (the
  bot's pause after a `429`) is never part of a group, neither its lead nor a member, even when it reads as a prompt
  after the bot got another username: it takes its owed path, and the messages behind it form their own group.
- Residual risks, stated: a wall clock ahead of Telegram's by more than a second shortens the wait, and a comment and
  its forwarded messages can then arrive as two prompts (the second one's text still marks every forwarded message).
  The frozen group lives in this device's rows: when the device that handed a group over with an outcome nobody can
  tell loses the owner, and a message that Telegram delivers late, within the gap, reaches the next device, that
  device builds a larger group under the same lead and event ID; the hub refuses it as `prompt_taken`, and the late
  message is settled without its text having arrived (as ADR-706 §4's residual risk of a second device).

### 3. Security
- Forwarded content is content of third parties.
  The block's ID is an HMAC of the bot and the lead's update under the
  bot's prompt key (`forwarded.nonce`, as the prompt's event ID), so the author of a forwarded text cannot know it and
  cannot close the block; every `<forwarded_message` and `</forwarded_message` inside a block (its text and its origin)
  is escaped (`<\forwarded_message`, `<\/forwarded_message`), as the agent program escapes its own wrapper tags.
  The
  verified sender of the prompt stays the user (`channel: "telegram"`, ADR-706 §4); the platform's hook line names the
  user as before, and the marking says which part of the prompt the user did not write.
- No added permission and no new route: the prompt goes through `telegram-prompt --session` like every text; the
  guest and the agent tool do not change, and the hub's status answer carries metadata only (two numbers).
- The text is content: it is never stored or logged.
  The log line of a group names the owner, the lead's update ID,
  the number of members and the state (`runner.telegram forwarded owner=… update_id=… members=… state=…`).

### 4. No migration
- The members' rows are the existing rows of `runner.telegram_update` (state and event ID); the wait and the hub's
  `forwarded_group` live in the daemon's memory (`inbound.GATHERS`, `inbound.GROUPS`, one entry per owner, dropped by
  `inbound.forget`); after a restart the next taken status brings the hub's values again, and a wait starts anew
  (then it waits at most once more).

### 5. Decisions on the device (E-76)
- The gap and the wait are the hub's (§2): the device applies no threshold of its own and adds no item to the
  inventory or the allow-lists.
  Without the hub's values it groups nothing (a visible `decision_missing`, no default
  of its own).
  The grouping itself carries out the hub's values on content the hub must not read, as the rest of the
  bridge does until it moves to the central executor (ADR-538 P4, work package WP-34).

## Consequences
- Hub: `PUT /v1/device/telegram/{owner}` answers `{forwarded_group: {gap_s, wait_s}}` instead of `{}`
  (`agent_hub.telegram.routes.FORWARDED_GROUP`); contract `api/device-telegram-put.response.json` with its fixtures and
  the note `contracts/changes/ADR-911.md`; `03-api.md` §6.1.
- Runner: `telegram.forwarded` (new: the text of a group), `telegram.inbound` (`classify` of a forwarded message and
  of a group, `take_group`, `group`, `gather_wait`, the members' marking and settling), `telegram.bridge`
  (`_send_locked` hands the hub's answer to `take_group`; `_settle_updates` handles a group as one update and waits
  `gather_wait`), `telegram.texts` (the text-only wording).
- Guest, agent tool, web: unchanged.
- Tests: `tests/platform/runner/telegram/test_forwarded.py` (the poller for real against the Bot API double, whose hub
  answer is checked against the response contract, the store a real PostgreSQL; every origin, the marking, the
  escaping, the grouping, the wait, the frozen group, the settling of members, a forwarded `/start`, the hub's values
  missing) and the changed expectations of `test_inbound.py`, `test_voice.py`, `test_bridge.py` and the hub's
  `test_status.py`.

## Alternatives considered
- Keep the text-only reply and tell the user to copy the text (the state before): the owner's directive rules it out.
- One prompt per forwarded message (no grouping): no wait on the device, but the orchestrator gets the user's "Task!"
  first and alone and starts on it without the material - the failure that led to this change.
- Group on the hub or in the guest: the hub must not read the content; the guest gets one prompt per hand-over and
  would need a window of its own on the same device.
- Pass forwarded text without a marking: the orchestrator could take a third party's text for the user's instruction.

## Deviation from DESIGN.md
None beyond ADR-001.
The deviation from E-62 / ADR-538 is ADR-706's; the device decides no threshold of its own (§5).
