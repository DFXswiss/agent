# ADR-993: The hosted orchestrator's questions as Telegram polls and answer buttons

Status: Accepted (2026-12-11, the user's request to the hosted orchestrator of the same day); amends
[ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) §1, §4, §5, §6 and §8; the open deviation from E-62 /
ADR-538 named there holds for this part too

- [KONZEPT](../KONZEPT.md): [E-69](../KONZEPT.md#e-69), [Idee 34](../KONZEPT.md#k-idee-34), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator asks its user a question with fixed options by writing one question block into its answer, built and checked by the new command `agent-platform telegram ask`;
  the runner's mirror, which sends that answer to the linked Telegram chats anyway, shows the block as a native poll (non-anonymous, one answer, 2 to 10 options) or as answer buttons, and a vote or a press of a linked account comes back as an ordinary Telegram prompt that names the question and the chosen option verbatim.
  One answer per question; the poll or buttons close after it; a typed reply stays a normal prompt; the orchestrator still gets no tool that sends to Telegram.

(Numbered after its pull request, `adr/README.md`.)

## Context

The user asked the hosted orchestrator over Telegram on 2026-12-11, verbatim: „kannst du mir eine frage in form eine
telegram umfrage senden?"
The orchestrator could not: ADR-706 gives it no tool that sends to Telegram (§8, "A send
tool or operation for the orchestrator" is a rejected alternative), and the mirror sends only text.
Its decision
(ADR-989, the user's directive „eigenständig die profesionelle version wählst und direkt selbst entscheidest"): build
the ability.

## Decision

### 1. The question block: written by the orchestrator, built by the agent tool

- `agent-platform telegram ask --question TEXT|- --option A --option B ... [--buttons]` (`agent_platform.telegramask`)
  builds a fenced code block with the info string `telegram-question` holding one line of JSON
  (`agent_runner.telegram.questionform`): `{v, kind, question, options, title, labels}`.
  It calls nobody (no hub, no
  pairing) and so runs in session mode (`relay.SESSION_ALLOWED`); `search` finds it ("telegram umfrage", "poll").
- The orchestrator writes the command's `answer` verbatim as its answer or as the end of it.
  The web chat shows it as
  written; the block is the orchestrator's own text, so no working permission is added (ADR-706 §8 stays: the mirror
  sends what the session wrote anyway).
- The tool decides everything Telegram shows - the runner only carries it out (E-76, ADR-820): `kind` is `poll` for 2
  to 10 options (Telegram's bound), `buttons` for 11 to 20 or with `--buttons`; `title` is the question in one line
  when it fits Telegram's 300 UTF-16 code units of a poll question, each label the option in one line when it fits the
  100 units of a poll option.
  When one of them does not fit, the full question and its options, numbered, go as a text
  above the block, the title becomes a fixed short line (when the question does not fit) and every label becomes the
  option's number with the option cut to the bound, so every label stays unique.
  `question` and `options` keep the
  text as written (at most 2000 and 500 characters), for the answer.

### 2. Out: the mirror shows the block as a poll or as buttons

- A message with exactly one block of that form (`questionform.parse`) is the text around the block, rendered as every
  answer (ADR-706 §11), then the question as the message's last part, counted in `parts_sent` like every part
  (`mirror.send`): a poll (`sendPoll`: not anonymous, so Telegram names the voter; one answer) or a text with one
  answer button per option, one per row (`sendMessage` with an inline keyboard, `callback_data` `a:<index>`).
  A text
  with no block, more than one, or one of another form goes as written - the check fails visibly, nothing is guessed.
- Telegram refusing the poll or the buttons with `400` gets the question as written with its options numbered
  (`questionform.plain`), so the person can still answer in a text - the same content in another representation, like
  the "as written" fallback of ADR-706 §11.
  Every other refusal is handled as for a part (§6 of ADR-706).
- Each message with a question is recorded per chat in `runner.telegram_question` (runner migration
  `20261211193735_telegram_question`): Telegram's message ID and date, the poll's ID, the session and assistant
  message it came from (one question for every chat it went to) and the question, its options and labels **sealed with
  the device's storage key** (purpose `telegram_question`, context `question:<owner>:<chat>:<message>`).
  This amends
  ADR-706 §5 ("the runner tables hold no text"): a vote names only the poll and an option's index, and the assistant
  message's draft lives one hour, so without these texts a later vote could not name what was chosen.
  They are sealed
  as the outbox drafts are, never in clear, never logged, and pruned after 30 days with the row.

### 3. In: a vote or a press becomes the user's prompt

- The long poll also asks for `poll_answer` and `callback_query` (`client.ALLOWED_UPDATES`).
- `questions.answer_of` judges one: it counts only from a linked account of the owner's record that is a person
  (`is_bot` false; a vote of an anonymous chat, `voter_chat`, is none), only for a question of this bot that went to that
  account's own chat (a press: in its private chat), and only as the question's **first** answer in any of the chats it
  went to (`store.claim_answer`, one transaction).
  Then it is a `PROMPT` whose text is
  `[Answer to the orchestrator's question: <question in one line>]` and, after a blank line, the chosen option as the
  orchestrator wrote it - the reply-context form of ADR-706 §12.
  It takes the path of every Telegram text (ADR-706 §4):
  held while the orchestrator cannot take it, handed to the guest's tool, which signs it as the user's prompt marked
  `channel: "telegram"`; its event ID is derived from the bot and the update as every one, with the date of the
  question's message as its time (a vote carries no date).
  The guest needs no change.
- Any other sender is refused silently and counted `refused` (ADR-706 §6).
  A vote taken back (no option) or a press of
  another form is settled without an answer.
  A vote or a press on a question answered before, not known on this device
  (another device sent it, or its row was pruned), or whose texts do not open gets the fixed text
  `texts.QUESTION_CLOSED` (English and German: the question is closed, write the answer as a message).
- A press is answered once, at its first handling (`answerCallbackQuery`: the app stops waiting and shows "✓ <label>"
  or that the question is closed); a stranger's press gets no answer.
  Best effort, a failure is logged by its kind.
- A typed message is a prompt as before: the person may always answer in their own words, also while the poll is open.

### 4. Closing after the answer

Once an answer update is settled, and at every pass of the mirror, every message of an answered question is closed once
(`questions.close_owed`): its poll stopped (`stopPoll`) or its buttons taken off (`editMessageReplyMarkup`).
A `400`
(closed before, the message gone) counts as closed; any other failure is logged by its kind and tried again at a later
pass, at most eight times; nothing while the bot's pause after a `429` holds, and a `401` is `Revoked`.
The one-answer
rule of §3 holds without it, so a poll that could not be closed still takes no second answer.

### 5. What does not change

No hub route, contract, hub migration or record changes; no new working permission (ADR-706 §8: the orchestrator still
has no tool that sends to Telegram, the block is its own answer text); no change of the guest.
The client's methods grow
by `sendPoll`, `stopPoll`, `editMessageReplyMarkup` and `answerCallbackQuery`.
The bridge's texts, chat IDs and
questions stay out of every log line.

## Security

- **Only the linked account answers.**
  A vote or a press counts only from a linked account in its own chat, for a
  question this bot sent to that chat; Telegram names the voter of a non-anonymous poll and the sender of a press.
  Any
  other is refused and counted, as a stranger's text is.
  The answer becomes the user's prompt only through the
  orchestrator's own tool, as every Telegram text (E3: a device never authors a prompt).
- **One answer per question**, claimed in one transaction before the hand-over; the poll or buttons close afterwards.
- **The texts at rest** are sealed with the storage key and bound to their row; a device that cannot open them answers
  the question as closed.
- **Residual risk, stated:** the question and its options pass through Telegram's servers like every mirrored answer
  (ADR-706 §5, not end-to-end encrypted).
  A device that took over the bot from another one does not know the former
  device's questions: a vote on them gets "closed", and the user writes the answer instead.

## Alternatives considered

- **A send tool or operation for the orchestrator** (ADR-706 rejected it): it would add a working permission.
  The block
  in its own answer needs none.
- **No stored texts, the answer read back from Telegram** (`stopPoll` returns the poll with its texts): every repeat of
  the hand-over after a held update would need them again, and the poll would close before the answer arrived.
  Sealed
  texts keep the hand-over repeatable.
- **Buttons only**: the user asked for a Telegram poll; buttons stay the form for more than ten options or on request.
- **The runner choosing poll or buttons and cutting the labels**: a decision on the device (E-76).
  The tool decides; the
  runner checks the form and carries it out.

## Consequences

- Agent tool: `telegram ask` (`agent_platform.telegramask`), in `relay.SESSION_ALLOWED`, in the guide.
- Runner: `telegram/questionform.py` (shared with the tool), `telegram/questions.py`, the mirror's last part, the
  inbound path of `poll_answer` and `callback_query`, four client methods, the storage purpose `telegram_question`,
  runner migration `20261211193735_telegram_question`, the fixed text `texts.QUESTION_CLOSED`.
- Rollout: runner only.
  An older runner mirrors the block as written (a code block in the chat) and asks for no votes;
  the orchestrator's guide names the command from the release of the tool on.
- Rollback: the migration is additive; an older runner ignores the table.
