# Runner logic inventory: additions for the Telegram bridge

After the inventory was read, `develop` added the Telegram channel of the hosted orchestrator (#706, ADR-706): the package `src/agent_runner/telegram/` with 13 files and about 3 200 lines.
All 13 files were read completely, together with ADR-706 and ADR-820 sections 2-3.
The package runs on the device that serves a user's hosted orchestrator; it polls the Bot API, admits and hands over texts, links accounts and mirrors the answers.
ADR-706 itself records it as an open deviation from ADR-538.
Line numbers refer to `develop` ffdd2a3 (the package is the same at f6e0f80, where it was read).

## Modules

`src/agent_runner/telegram/__init__.py` | none - package marker
`src/agent_runner/telegram/bot.py` | TG-10
`src/agent_runner/telegram/bridge.py` | TG-01, TG-02, TG-03, TG-04, TG-05, TG-06, TG-07, TG-10
`src/agent_runner/telegram/client.py` | TG-06, TG-10
`src/agent_runner/telegram/forms.py` | TG-04, TG-11
`src/agent_runner/telegram/forwarded.py` | none - the text of a prompt with forwarded messages (ADR-911; its gap and wait are the hub's)
`src/agent_runner/telegram/inbound.py` | TG-06, TG-07, TG-08, TG-09
`src/agent_runner/telegram/linking.py` | TG-11, TG-12
`src/agent_runner/telegram/markup.py` | none - a format: Markdown as Telegram HTML and its parts (ADR-706 §11)
`src/agent_runner/telegram/mirror.py` | TG-02, TG-13, TG-14
`src/agent_runner/telegram/questionform.py` | none - a format: the question block of ADR-993 and its check
`src/agent_runner/telegram/questions.py` | TG-15 (ADR-993)
`src/agent_runner/telegram/receipts.py` | TG-14 (ADR-706 §12)
`src/agent_runner/telegram/reconcile.py` | TG-01
`src/agent_runner/telegram/requests.py` | none - handler table of the device request `telegram.link`, no rule of its own
`src/agent_runner/telegram/store.py` | TG-01, TG-03, TG-07, TG-14
`src/agent_runner/telegram/tasks.py` | TG-02
`src/agent_runner/telegram/texts.py` | TG-09

## Items

### TG-01  The device puts itself and one of its sessions forward as the server of the owner's bot
- where: `src/agent_runner/telegram/bridge.py` `hosted` (134), `targets` (145), `candidates` (172), `following` (181), `_send_locked` (524), `Bridge.align` (701); `src/agent_runner/telegram/store.py` `serve` (103), `retire` (246); `src/agent_runner/telegram/reconcile.py` `step` (13)
- names: `agent_runner.telegram.bridge:candidates`, `agent_runner.telegram.bridge:targets`, `agent_runner.telegram.bridge:following`, `agent_runner.telegram.bridge:hosted`, `agent_runner.telegram.bridge:RETIRING`, `agent_runner.telegram.store:serve`, `agent_runner.telegram.store:retire`
- kind: elect, choose, rank, local-state
- decides: which owners this device starts a poller and a mirror for (every owner with a cached bot record and a local main session it judges to be a hosted orchestrator), which local session it offers the hub (the newest first), and after a `403` which candidate it offers next (round robin over its own list); the session a Telegram text goes to is the one in its row `runner.telegram_poll`.
- inputs: the local session table, the verified log (private organization), the local rights profile, the cached credential record, the hub's answer to the status.
- hub knows today: the session it names itself and whether it took a status; not the device's candidate list or its rotation.
- two devices differ: each device with an orchestrator session of the owner keeps asking with its own candidate; a device with an ended session still holds the row and answers "not running" while another serves.
- verdict: moves
- why: one device per owner running a shared job is an election (ADR-820 section 4); the hub already knows the session and device and only confirms; it names the server in the desired state, and nothing polls unless named.
- adr538: P4
- risk: high

### TG-02  The device sets the cadence of the bridge
- where: `src/agent_runner/telegram/bridge.py` `_failed` (194), `poll_once` (418), `serving` (678), `Bridge.mirror_pass` (735), `Bridge.loop` (750), `Bridge.run` (773), `_command_menu`; `src/agent_runner/telegram/mirror.py` `_typing` (ADR-706 §11, §12); `src/agent_runner/telegram/tasks.py` `run_bridge` (12)
- names: `agent_runner.telegram.bridge:TICK_S`, `agent_runner.telegram.bridge:IDLE_S`, `agent_runner.telegram.bridge:MIRROR_S`, `agent_runner.telegram.bridge:serving`, `agent_runner.telegram.bridge:_failed`
- kind: schedule, retry-policy, threshold
- decides: that owners are looked at every 5 s, that a retired, revoked or mismatched owner is asked again every 30 s, that the mirror runs every 2 s, that "typing…" is renewed while the session is `prompt_delivering` or `working` (when the next 2 s pass would come after Telegram's 5 s, `TYPING_SHOWN_S`, a fact of the protocol listed as `transport`;
  a chat that answered `403` not again in the turn), that the command menu is set once per record version and start of the owner's bridge, and that a conflict, an unreachable Bot API or an unreachable hub waits the device's own backoff.
- inputs: the device's clock, the answers of the Bot API and of the hub, the local row state.
- hub knows today: only the status requests that result; ADR-706 section 10 names the 30 s in prose.
- two devices differ: versions with other constants ask the hub and the Bot API at other rates; a restart resets every backoff.
- verdict: moves
- why: when and how often business work runs is a schedule (ADR-820 section 2); the intervals become fields of the bridge's order, and the central executor that holds the token keeps the rhythm.
- adr538: P4
- risk: low

### TG-03  The device judges the bot's state and stops or resumes the channel
- where: `src/agent_runner/telegram/bridge.py` `_with_record` (211), `_checked_bot` (224), `_pass` (283), `_reportable` (652); `src/agent_runner/telegram/store.py` `set_record` (116)
- names: `agent_runner.telegram.bridge:_checked_bot`, `agent_runner.telegram.bridge:_reportable`, `agent_runner.telegram.store:STOPPED`, `agent_runner.telegram.store:set_record`
- kind: measure-decide, local-state, admit
- decides: that `getMe` is asked once per record version and daemon start, that another ID or a non-bot is `mismatch`, that `mismatch` and `token_revoked` end polling and sending until the record changes, that another bot resets offset, counters and update rows, and which states are withheld from the hub (`unchecked`, a state of another record, `ok` without a confirmed version).
- inputs: the answer of `getMe`, the opened record, the row `runner.telegram_poll`, a set in the daemon's memory.
- hub knows today: the reported state with record ID and version, and the bot ID with `ok`.
- two devices differ: a device that checked an older token holds another state than the one serving; the memory of passed checks is lost at restart.
- verdict: moves
- why: the measurement stays with whoever calls the Bot API, but using it to stop, resume or reset the channel is measure-decide; the holder of the token reports the raw answer and the hub sets the state.
- adr538: P4
- risk: medium

### TG-04  The device holds back counters for a window to spare the hub's audit
- where: `src/agent_runner/telegram/bridge.py` `outgoing` (456), `_send_locked` (524); `src/agent_runner/telegram/forms.py` `COUNTER_WINDOW_S` (39)
- names: `agent_runner.telegram.forms:COUNTER_WINDOW_S`, `agent_runner.telegram.bridge:outgoing`, `agent_runner.telegram.bridge:COUNTED`
- kind: threshold, schedule, local-state
- decides: that higher `refused` and `blocked` counters alone reach the hub at most once per 300 s and that the last reported values are sent in between.
- inputs: the row's counters, the last reported ones, a time in the daemon's memory.
- hub knows today: the delayed counters; it relies on the device's window for the size of its audit.
- two devices differ: a restarted device or one of another version sends counters at once.
- verdict: moves
- why: a rate window is a threshold that is policy; the device reports what it counted and the hub folds repeats in its own audit window, which already has that length.
- adr538: none
- risk: low

### TG-05  The device repairs its cached bot record by rules of its own
- where: `src/agent_runner/telegram/bridge.py` `_behind_link` (392), `_fetch_newer` (579), `_replaced` (611)
- names: `agent_runner.telegram.bridge:_fetch_newer`, `agent_runner.telegram.bridge:_replaced`, `agent_runner.telegram.bridge:_behind_link`, `agent_runner.telegram.bridge:REFUSED_FETCHES`
- kind: fallback, retry-policy, local-state
- decides: when a refused status makes it fetch the record again, that a record of another ID at a lower version replaces the cached one although the cache's rollback guard refused it, which refusals are tried again and which are remembered, and that polling waits while its own link write is not cached.
- inputs: the hub's refusal code, the cached record, the row's `linked_version`, a map in the daemon's memory.
- hub knows today: its own record and the refused statuses; not the replacement or the remembered refusals.
- two devices differ: a restarted device retries a refused fetch that another no longer tries; each catches up at another time.
- verdict: removed
- why: it only reconciles the device's credential cache with the hub; the cache leaves the device with the strip and the central executor reads the record where it is kept.
- adr538: P6
- risk: medium

### TG-06  The device decides who may write to the orchestrator and what counts as a prompt
- where: `src/agent_runner/telegram/inbound.py` `classify` (217), `_act` (518), `handle` (530); `src/agent_runner/telegram/bridge.py` `_long_poll` (337), `_skip` (362); `src/agent_runner/telegram/client.py` `ALLOWED_UPDATES` (77)
- names: `agent_runner.telegram.inbound:classify`, `agent_runner.telegram.inbound:SERVICE_FIELDS`, `agent_runner.telegram.inbound:_act`, `agent_runner.telegram.bridge:_skip`, `agent_runner.telegram.client:ALLOWED_UPDATES`
- kind: admit, policy-check, fallback
- decides: that only a text of a person in a private chat whose user and chat are a linked account becomes a prompt, that forwarded, edited and non-text messages get the text-only answer, that service messages are ignored, that every other sender is refused and counted, and that an update too large to read is confirmed unread without telling its sender.
- inputs: the update's content, the accounts of the opened record, the bot's username.
- hub knows today: the counters `refused` and `blocked` and the prompts that arrive; no verdict.
- two devices differ: versions with other rules admit or refuse the same message differently.
- verdict: moves
- why: admitting work by a rule applied to content is admit and policy-check; the hub must not read the content, so the central executor applies the one rule (ADR-820 section 1).
- adr538: P4, P7
- risk: high

### TG-07  The device keeps an undelivered text until its age ends it
- where: `src/agent_runner/telegram/inbound.py` `_prompt` (401), `_not_ready` (420), `_hand_over` (464), `_refused` (483), `_hold` (497); `src/agent_runner/telegram/bridge.py` `_settle_updates` (245); `src/agent_runner/telegram/store.py` `mark` (285)
- names: `agent_runner.telegram.bridge:HOLD_S`, `agent_runner.telegram.inbound:MAX_HOLDS`, `agent_runner.telegram.inbound:KEEP`, `agent_runner.telegram.inbound:_hold`, `agent_runner.telegram.inbound:_refused`, `agent_runner.telegram.inbound:_not_ready`
- kind: retry-policy, threshold, fallback, local-state
- decides: that a text waits while the session is paused, starting or on an older guest, that it is offered again every 5 s, after 60 times every 30 s with a word to its chat, until it is 23 hours old (`KEPT_MAX_S`, since 2026-12-24), which refusals keep it and which end it, that an unknown outcome is handed over again, and that one waiting update stops the batch behind it;
  since 2026-12-11 also which state of the orchestrator's connection gets a fixed text at once instead of a silent wait (`_judge`: the hub's view names nothing on its way, an `open` pairing, or a live pairing that is not the row's; `_first_prompt`: a session in `prompt_delivering` without a prompt on its way).
- inputs: the local session state, the pairing row, the guest's features, the guest's answer, the attempts in `runner.telegram_update`, the hub's view of the orchestrator's connection (`GET /v1/device/sessions/{id}/orchestrator`), the open rows of `runner.prompt_delivery` and the task's recent prompts not routed yet (`queue.unrouted_recent`).
- hub knows today: accepted prompts and a repeat it refuses as `prompt_taken`; no held or abandoned text.
- two devices differ: attempts live on the device, so a text that moves to another device starts at zero; other constants give up sooner or later.
- verdict: moves
- why: a count and schedule of business work is a retry-policy; the delivery order carries the attempts and the time limit, and the hub decides from the session state it holds whether a text waits or ends.
- adr538: P7
- risk: high

### TG-08  The device resumes the paused orchestrator because a Telegram text waits
- where: `src/agent_runner/telegram/inbound.py` `_resume` (437)
- names: `agent_runner.telegram.inbound:_resume`
- kind: choose, admit, local-state
- decides: that a paused session is resumed for a waiting text, not during the device's backoff, not while a credit or model pause holds it, and a `resuming` session only while the resumer's in-memory count names a failed attempt.
- inputs: the local session state, the deliverer's backoff, the resumer's attempts in memory, the local pause check.
- hub knows today: the resulting state change of the session; not why or by which rule.
- two devices differ: after a restart the count is gone and the bridge no longer resumes, so the same text waits on one device and is delivered on another.
- verdict: moves
- why: resuming a session is an order of the hub in WP-07; a waiting Telegram text is one more reason the hub knows of, not a second rule on the device.
  The item stays in WP-34 (its file) and depends on WP-07.
- adr538: P7
- risk: medium

### TG-09  The device chooses and words the platform's replies and sends each at most once
- where: `src/agent_runner/telegram/inbound.py` `send_fixed` (252), `_fixed` (285), `_final` (305), `_uncertain` (311), `_start` (328), `_linked` (381), `_status` (ADR-706 §12); `src/agent_runner/telegram/texts.py` `ALL` (52)
- names: `agent_runner.telegram.inbound:send_fixed`, `agent_runner.telegram.inbound:_fixed`, `agent_runner.telegram.inbound:_final`, `agent_runner.telegram.inbound:_linked`, `agent_runner.telegram.texts:ALL`
- kind: choose, retry-policy, policy-check
- decides: which of the fixed texts (`texts.ALL`: 28 since the amendment of ADR-706 §4 of 2026-12-24, with `/help` and the four `/status` texts) answers which outcome, which `/status` text the session's local state gets, that an update with an unknown hand-over only ever ends with "may not have arrived", that a kept message is told each reason once,
  that a failed fixed text is never sent again except after a rate limit,
  that the end-to-end notice goes once per account, and the wording.
- inputs: the update's stored state, the Bot API's answer, the notice row, the constants of `texts.py`.
- hub knows today: nothing; no text and no outcome reaches it.
- two devices differ: versions send other wording; the notice record is per device, so an account gets it again from another device.
- verdict: moves
- why: what the platform says to a person and how often is the same for every user; the texts and the reply rule are kept once at the central executor, and the notice record follows the account.
- adr538: P4
- risk: low

### TG-10  The device sets the pause after a rate limit and keeps it in memory
- where: `src/agent_runner/telegram/client.py` `Pause` (175), `TelegramClient._call` (343), `TelegramClient._retry_after` (406); `src/agent_runner/telegram/bot.py` `pause_of` (123); `src/agent_runner/telegram/bridge.py` `_settle_updates` (245)
- names: `agent_runner.telegram.client:TelegramClient._retry_after`, `agent_runner.telegram.client:DEFAULT_RETRY_AFTER_S`, `agent_runner.telegram.client:MAX_RETRY_AFTER_S`, `agent_runner.telegram.client:Pause`, `agent_runner.telegram.bot:pause_of`
- kind: fallback, threshold, local-state
- decides: that a `429` without a named wait pauses the bot 30 s, that no wait exceeds one hour, and that the pause covers poller, mirror and fixed texts of one bot in this daemon's memory only.
- inputs: the body and header of the `429`, the device's monotonic clock.
- hub knows today: nothing.
- two devices differ: a restart forgets the pause and calls again at once; another device holding the token knows no pause.
- verdict: moves
- why: honouring the provider's wait is transport, but the default when none is named and the cap are a fallback and a threshold; the pause belongs to the bot, so it is kept where the token is held.
- adr538: P4
- risk: low

### TG-11  The device decides which Telegram account is linked to the owner
- where: `src/agent_runner/telegram/linking.py` `handle` (112), `_record_missing` (132), `start_argument` (144), `on_start` (174), `with_account` (219)
- names: `agent_runner.telegram.linking:on_start`, `agent_runner.telegram.linking:MAX_MISSES`, `agent_runner.telegram.linking:MAX_SENDERS`, `agent_runner.telegram.linking:CODE_LENGTH`, `agent_runner.telegram.linking:links`, `agent_runner.telegram.forms:MAX_ACCOUNTS`
- kind: admit, threshold, local-state, policy-check
- decides: that a `/start` whose code hash matches the open request links the sender's account and chat, that a sender is barred after five wrong codes, that 1 000 senders are counted per request and further strangers are barred at once, that at most ten accounts are linked, and that the open request and its misses live in memory.
- inputs: the code hash of the device request, the text of the `/start`, the sender's user and chat ID, the opened record.
- hub knows today: the request kind, its answer and the record's new version; never the code, the account or the misses.
- two devices differ: a restart loses the open request and the misses; a device that does not serve cannot link although the request reached it.
- verdict: moves
- why: who links which chat to which person is an authorization rule on content the hub must not read; the central executor compares the code and counts misses once per request.
- adr538: P4
- risk: high

### TG-12  The device writes the credential record of a link with its own retry rule
- where: `src/agent_runner/telegram/linking.py` `_send` (229), `_prepared` (244), `add_account` (277)
- names: `agent_runner.telegram.linking:add_account`, `agent_runner.telegram.linking:_send`, `agent_runner.telegram.linking:_prepared`
- kind: retry-policy, choose, fallback
- decides: that the record's next version is sealed under the newest key epoch the device knows, that a `version_conflict` is read and written again a fixed number of times, that a write lost in transport is repeated on the delays of the request service, and that every failure is answered `upstream_error`.
- inputs: the fetched record, the device's key epochs, the hub's refusal code, `cache.PUT_ATTEMPTS`, `RESPOND_DELAYS`.
- hub knows today: each write with its expected version and request ID.
- two devices differ: devices with other known epochs or counts seal differently or give up at another point.
- verdict: moves
- why: sealing and writing a user's credential is a credential function of the central executor; the write-conflict rule is the hub's version rule of WP-24 (`epoch` and `attempts` named in the answer).
- adr538: P4, P6
- risk: medium

### TG-13  The device chooses which answers go to which chat, and in which order
- where: `src/agent_runner/telegram/mirror.py` `_due` (102), `_output` (151), `pending` (162), `mirror_once` (291), `_mirror` (317)
- names: `agent_runner.telegram.mirror:pending`, `agent_runner.telegram.mirror:_output`, `agent_runner.telegram.mirror:_due`, `agent_runner.telegram.mirror:Mark`, `agent_runner.telegram.mirror:mirror_once`
- kind: choose, schedule, policy-check, local-state
- decides: that only assistant text of the served session is mirrored, to every linked chat from its link time on, that a chat's later messages wait behind one that waits, that nothing goes out before the hub took a status and `getMe` confirmed the version, and how far back the drafts are read (a high-water mark in memory).
- inputs: the session's local event drafts opened with the storage key, the record's accounts, the rows `runner.telegram_out`, the outbox position.
- hub knows today: nothing of what was mirrored; only the `blocked` counter.
- two devices differ: the marks and rows are per device, so after a move the new device reads from the session's start and may send again what the former one sent.
- verdict: moves
- why: what content goes to which recipient is a choice on session content; ADR-538 P7 takes the reading of session content off the device, and the ledger of what was sent follows the session.
- adr538: P7
- risk: high

### TG-14  The device retries, abandons and forgets mirrored messages by its own counts and ages
- where: `src/agent_runner/telegram/mirror.py` `_gaps` (200), `_retry_at` (238), `send` (249), `_deliver` (301); `src/agent_runner/telegram/receipts.py` `mark`, `answered`, `clear_owed`; `src/agent_runner/telegram/store.py` `open_out` (351), `OUT_RETAIN_S` (371), `prune_out` (377)
- names: `agent_runner.telegram.mirror:MAX_ATTEMPTS`, `agent_runner.telegram.mirror:_retry_at`, `agent_runner.telegram.mirror:KEEP_PENDING`, `agent_runner.telegram.mirror:_gaps`, `agent_runner.telegram.store:OUT_RETAIN_S`, `agent_runner.telegram.store:OPEN_LIMIT`
- kind: retry-policy, threshold, fallback
- decides: that a server error or timeout is retried with backoff until the draft is gone, that a wrong-form answer or a conflict fails the message at the eighth attempt, that a `400` fails it at once (except Telegram's "can't parse entities", after which the part goes again as written, the owner's order of 2026-12-10, ADR-706 §11) and a `403` marks the chat blocked,
  that a message whose draft is gone becomes a gap with one gap text per chat, that the receipt reaction of a prompt is set once and taken off after the next answer without a retry of its own (ADR-706 §12), and that mirror rows and the read window end after seven days.
- inputs: the Bot API's error kind, attempts and `next_at` of the row, the device's clock, the age of drafts.
- hub knows today: nothing but the `blocked` counter.
- two devices differ: other constants abandon a message at another attempt; the retention decides on each device whether an old answer is sent again.
- verdict: moves
- why: a retry count of business work and a retention period are policy (ADR-820 section 2); they become fields of the mirror's order and the ledger is kept centrally.
- adr538: P4, P7
- risk: medium

### TG-15  The device decides which vote answers a question of the orchestrator, closes its poll and keeps its texts
- where: `src/agent_runner/telegram/questions.py` `answer_of`, `_option_answer`, `close_owed`, `CLOSE_ATTEMPTS`; `src/agent_runner/telegram/store.py` `claim_answer`, `to_close`, `QUESTION_RETAIN_S`, `prune_questions` (ADR-993)
- names: `agent_runner.telegram.questions:CLOSE_ATTEMPTS`, `agent_runner.telegram.store:QUESTION_RETAIN_S`
- kind: retry-policy, threshold, admit
- decides: that a vote or a press counts only from a linked account in its own chat and only as the first answer of the question in any chat it went to, that a later one or one on a question not known here gets the "closed" text, that the poll or buttons of an answered question are closed with at most eight failed attempts (a `400` counts as closed),
  and that a question's row with its sealed texts is kept 30 days.
- inputs: the update's sender, chat and option, the device's rows of the questions it sent, the Bot API's error kind, the device's clock.
- hub knows today: nothing (the question is the orchestrator's own answer text; the answer becomes its prompt).
- two devices differ: a device that did not send a question answers a vote on it as closed; other constants close at another attempt or forget a question at another age.
- verdict: moves
- why: an admission of an answer, a retry count and a retention period are policy (ADR-820 section 2); with the bridge they move to the central executor and the order of the hub (WP-34).
- adr538: P4, P7
- risk: low
