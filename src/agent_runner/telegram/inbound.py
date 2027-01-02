"""One Telegram update of an owner's bot (ADR-706 section 4, inbound): who may write, what reaches the orchestrator,
what is answered.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

`classify(update, bot)` - only a `message` with a `text` from a person (`from` present, `from.is_bot` false) in a
private chat (`chat.type == "private"`) whose `from.id` is a linked account of the owner's record and whose chat is that
account's chat is a prompt. A `/start` of a private chat from a person is the link (`telegram.linking`) - also from an
account that is not linked yet; a `/start@<name>` only when `<name>` is the bot's username of the record
(`linking.start_argument`), otherwise it is text like any other. A bare `/start` (no code) of a linked account is
settled without an answer and counts neither as a wrong code nor `refused`; any other `/start` of a linked account that
links nothing (a wrong code, which still counts as a miss of that sender, a barred sender, no open request) is settled
without an answer and not counted `refused` either. A linked account gets the end-to-end notice once (`_linked`). A
voice message of a linked account (`media.voice_of`, ADR-835) is a prompt too, whose text the guest transcribes
(`VOICE`); a document, a photo or an audio file (`FILES`, ADR-908: the owner's decision of D-835-2, option F1) is a
prompt too, whose text is its caption and to which the guest's tool attaches the file (`media.file_of`) - a guest
without the change `ADR-908` (`FILES_GUEST`) answers it with the fixed text that files are not accepted yet, once per
album (`media_group_id`, `_once_per_album`). A forwarded message of a linked
account (`forward_origin`: another person wrote it, ADR-911) is a prompt too, whose text is made by
`telegram.forwarded` - its text or caption in a marked block with its origin, and what is not passed on named there -
together with the account's own texts and other forwarded messages of the same group (`group`): the messages of one
chat that follow each other within the hub's `gap_s` by their Telegram `date` become one prompt, which the bridge hands
over only once the hub's `wait_s` passed after the newest one (`gather_wait`); without the hub's values
(`take_group`) nothing is grouped. A forwarded `/start` is a forwarded message, never a link; a forwarded picture or
file is a forwarded message too (its caption in its block, the file named as not passed on), never an attachment. An
authorized private message
of another kind (sticker, video, an `edited_message` - also of a forwarded message -, any other message without
text) gets the fixed text-only answer, also once per
album (an album of videos); a service
message in that chat (`SERVICE_FIELDS`: a message pinned, a setting changed) is settled without an answer and not
counted `refused`. Everything
else - another
person, a group or supergroup, a `channel_post`, a bot, no `from`, any other update kind - gets no answer and is counted
`refused`.

The bridge's own commands and the reply context (ADR-706 section 12, the owner's order of 2026-12-10, as OpenClaw and
nanobot do): `/help` and `/status` alone (`command`; with `@<name>` only for the bot's username of the record) of a
linked account are answered with a fixed text (`texts.HELP`; `_status`: the session's state as this device holds it)
and never handed over; with more text, or for another bot, they are prompts like any other text. The text of a text
prompt that replies to a message carries the part quoted, or that message's text or caption, in one line before it
(`with_reply`) - not of a forwarded message, which another person wrote, and not the caption of a picture or a file,
which goes as it is (ADR-908); an own text of a group (ADR-911) keeps that line before it in the group's text. A
prompt, a voice message or a picture or file (each message of an album on its own) the orchestrator took (`accepted`,
or the hub's `prompt_taken`) gets the receipt reaction on its message (`receipts.mark`), a group's prompt on every
message of the group, the first one first (`_receipts`); the mirror takes them off once the next answer reached the
chat.

A vote in a poll of the orchestrator's question or a press of one of its answer buttons (a `poll_answer` or a
`callback_query`, ADR-993) is judged by `questions.answer_of` instead of `classify`: the first answer of a linked
account is a prompt whose text names the question and the chosen option (handed over as every text, with the event ID
of the update and the date of the question's message), a later one or one on a question not known here gets
`texts.QUESTION_CLOSED`, a vote taken back is settled without an answer, and any other sender is refused. A press is
answered once at its first handling (`questions.acknowledge`), and once such an update is settled the messages of the
answered question are closed (`questions.close_owed`).

`handle(context, poll, bot, client, update)` - `SETTLED` when the update is settled (the poller confirms its offset),
`LINKED` when it is settled and linked an account (the poller confirms it and ends the batch: the rest is judged at the
next pass with the record that names the new account), `WAIT` when it must wait (the poller stops the batch there and
offers it again):

- **kept** (ADR-706 section 4, amendment of 2026-12-24): a message the orchestrator cannot take is never dropped for
  it. Its offset stays unconfirmed, so Telegram holds the message and this device only its row; the chat is told once
  that it is kept and why (`_park`, `_tell`: `texts.NOT_RUNNING`, `NOT_CONNECTED`, `NOT_APPROVED`, `FIRST_MESSAGE` or
  `NO_CREDIT` with the page's link, `RECONNECTING`, or `KEPT` after `MAX_HOLDS` silent passes), it is offered again
  every `bridge.IDLE_S` and handed over as soon as the orchestrator can take it - also a new session of it, with the
  same event ID, so once. Messages behind it are kept in order (`_keep_behind`, `texts.KEPT`; the chat of another
  linked account gets the reason itself); what the bridge answers itself is answered meanwhile. The bounds: the
  message's age (`KEPT_MAX_S`, then `texts.NOT_KEPT`),
  `client.UPDATE_LIMIT` messages told at a time (`texts.KEPT_LAST` says so on the last; Telegram holds the others),
  Telegram's own size of a message. "Kept" below means this.
- **prompt**: the orchestrator's session (`telegram_poll.session_id`) ended - stopped, failed, stopping, no longer known
  on this device -: kept with the "not running" text, nothing is started; paused or running with its orchestrator
  revoked (`runner.orchestrator` `ended`): kept with `texts.NOT_CONNECTED`, not resumed, only its owner connects it
  again. Paused while its organization has no credit left (`pause.no_credit`): kept with `texts.NO_CREDIT`. Paused or
  running without a `runner.orchestrator` row, or with a row whose keys are only `registered`: the hub is asked how its
  orchestrator's connection stands (`_connection`, `GET /v1/device/sessions/{id}/orchestrator`: a request of the owner's
  browser that waits for keys, or the session's live pairing with its state) - only the owner's browser connects one
  (the page "Orchestrator", ADR-082 section 6), so a main session started without that page has none. Where waiting
  alone cannot connect it (`_judge`) the fixed text goes at once, the message is kept and the session is not resumed for
  it (production 2026-12-11: such a session was woken for every text): `texts.NOT_CONNECTED` when the hub names
  neither (nobody connected it, or the row's pairing expired), and for a live pairing this device has no row of or
  another one than the row's (it never hands that pairing over); `texts.NOT_APPROVED` for the row's own pairing still
  `open` (only the owner's browser approves it). A running one whose connection runs (keys on their way, the row's
  pairing `confirmed` with its handover to come), or whose answer did not come, is kept with a `held ... reason=` line;
  the row's pairing `active` goes on to the hand-over. A session waiting in its terminal (`prompt_delivering` without
  a prompt on its way, KONZEPT E-56) gets `texts.FIRST_MESSAGE` at once: its orchestrator cannot be connected before a
  prompt of the web client makes it run (`_first_prompt`); one whose first prompt is on its way - open in the runner's
  queue, or stored for its task within `deliver.HOLD_S` and not routed yet (`_prompt_open`) - is kept with its
  reason. Each kept message logs `kept ... reason=` once per reason (`_kept_line`).
  Paused
  (`deliver.RESUMABLE`): resumed by the existing path (`prompts.resume` under the
  delivery's lock, as `prompts.deliver` resumes; read again under that lock, resumed only while still resumable and not
  `pause.deferred`, not during its backoff after a `retry`, and a `resuming` session only while the resumer counts a
  failed attempt for it, `_resume`) and kept. Starting: kept. Running on a guest without the
  change `ADR-706` (`GUEST`: an older golden has no Telegram route): kept. Running: the update is stored `delivering`
  with its event ID, then the guest's agent tool signs the text as a prompt of its own task with that event ID
  (`guestlink.orchestrator_telegram`, ADR-706 section 4) - `prompt_id(bot, update)` at the first hand-over, the stored
  one at every later hand-over on this device, also after a new token of the same bot (another device, or this one
  after a record of another bot dropped the rows, derives it afresh: the residual risk of ADR-706 section 4): an answer
  stores `accepted`
  with the prompt's `event_id`; `id_conflict` (`prompt_taken`: the hub holds that prompt, handed over before - by this
  device after a lost answer, or by another device that served the bot) stores `accepted` too and sends nothing;
  `state_conflict` with the cause
  `not_orchestrator` (the hub names no running hosted orchestrator for this session) is kept with the "not running" text
  at once; a `state_conflict` without a cause or a `not_found` (the orchestrator is not claimed in the VM) asks the hub
  as above (`_unclaimed`) and is kept with its fixed text at once where waiting cannot claim it - the row's pairing
  expired unclaimed, or a live pairing that is not the row's -, and `texts.RECONNECTING` at once where the hub names the
  row's pairing `active` with its claim `missing` (the hub measured the claim lost in the session's VM after a VM switch
  and restores it; `pairing.claim` of its device view); an `active` pairing without that measurement, and any other
  `state_conflict`, keeps it;
  `request_invalid`
  (nothing was sent, and this text never will be) gets the fixed "not delivered" text; anything else - a timeout, an
  unreachable guest, `unavailable`, an outcome nobody can tell - keeps it too, and it is handed over again with the
  same event ID: the hub refuses a repeat (`prompt_taken`, then `accepted`), so the text arrives at most once (but for
  the residual risk above).
- **voice** (ADR-835): the same path as a prompt, with three differences. A voice message longer than
  `media.VOICE_MAX_SECONDS` or larger than Telegram's download bound by its named size gets its fixed text at once ("too
  long", "too large"). Only a guest with the change `ADR-835` (`VOICE_GUEST`, the route
  `.../orchestrator/telegram/voice`) takes it; an older golden keeps it like any prompt. Right before each hand-over the
  audio is downloaded (`media.fetch`, held in memory for that hand-over only): `FileTooLarge` and Telegram's own refusal
  of a file that is too big get the "too large" text, any other `400` and a `404` of either (`NOT_FOUND`; also a `2xx`
  with `ok: false` and such an `error_code`) and a `getFile` answer without a usable `file_path` (`FileUnavailable`)
  the text that the voice message could not be fetched from Telegram (`texts.NOT_FETCHED`: Telegram will not give this
  file - an unknown or expired `file_id`, a path it no longer serves -, and the person can only send it again), a `401`
  raises `Revoked`, every other failure keeps the update (nothing was handed over) - one that did not reach Telegram
  or ran out of time (`UNREACHABLE`) is not downloaded again before `VOICE_HOLD_S` -, bounded by `MAX_HOLDS`: a
  download that failed in the last of them gets `texts.NOT_FETCHED`. A pass while the bot's pause after a `429` holds
  downloads nothing and counts no pass. Each pass that downloads is counted in the stored
  `attempts` before the download starts (`_count_pass`), so a daemon that crashes during the download or hand-over (a
  crash loop, which never reaches a hold) still runs into `MAX_VOICE_HOLDS` (below), its only bound. The guest
  transcribes it and its tool signs the transcript as the prompt; the guest's `request_invalid` with the cause
  `untranscribable` or `voice_too_long` (the decoded audio is longer than the bound) gets that fixed text - nothing was
  sent; its `unavailable` with the cause `transcriber_unavailable` (the transcription's call failed, the audio was not
  judged) keeps the update without an unknown outcome - after `MAX_UNAVAILABLE_HOLDS` such answers in a row (a failed
  download between them keeps the count) it is
  settled with "not delivered" ("may not have arrived" after an unknown outcome), so the owner's later texts do not wait
  behind it for hours. Every hold of a voice message after its
  hand-over - that one, a refusal of `KEEP` and an outcome nobody can tell - is neither downloaded nor handed over again
  before `VOICE_HOLD_S` (`_hold_handed`; the poller waits that long, `voice_wait`; a kept one longer, `_space`). The
  guest's `state_conflict` with the cause `voice_in_progress` (a former hand-over of the same voice message still
  transcribes) keeps the update with an unknown outcome, the cause `transcriber_busy` (another voice message is being
  transcribed; the guest runs one at a time) without one; either way it is neither downloaded nor handed over again
  for `VOICE_HOLD_S`, for `VOICE_HOLD_MAX_S` from the first such refusal since the last hand-over with another outcome
  (or since a restart) - not ended by `MAX_HOLDS`, though these passes count in the stored `attempts` -, then its chat
  is told that it is kept (`_voice_busy`). Every fixed text that settles it
  of a voice message after its download or hand-over that is kept for the bot's pause is owed (`_voice_text`,
  `_VoiceWait.owed`): a later pass sends only that text, without a new download or hand-over, however long the pause
  lasts; its wait goes when the update settles, whatever it reads as then, at the owner's next update after a record of
  another bot (`handle`), and when the owner's bridge stops or the owner retires here (`forget`: the owner's updates
  are not polled any more; a hand-over still running then keeps nothing afterwards, `_Item.epoch`). The waits live in
  the daemon's memory and start anew after a restart, which also forgets an owed text: the next pass downloads and
  hands the voice message over again. The update's stored passes bound such repeats across restarts: a voice message
  without a wait whose stored passes reached `MAX_VOICE_HOLDS` is settled with "not delivered" ("may not have
  arrived" after an unknown outcome) without a download (`_voice_prompt`). An update found `delivering` (the daemon
  stopped after the hand-over) is handed over again the same way. An update whose hand-over had an unknown outcome
  (`unknown` on its row, also one found `delivering`) is kept like any other - its repeat carries the same event ID -,
  but where a text settles it (`request_invalid`, its age) that text is "may not have arrived" (`uncertain`), never
  "not delivered" or "not kept"; an account no longer linked settles it `uncertain` with no text (the chat is no longer
  linked), never counted `refused`.
- **group** (ADR-911): the prompt of a group is the update of its first message (the lead): its event ID, its holds,
  its passes and its fixed texts are the lead's. The other messages (the members) are marked `delivering` with the
  lead's event ID at its first hand-over, which freezes the group: from then on only those members belong to it
  (`group`), so a message that came later becomes a prompt of its own and is never refused as `prompt_taken` with a
  text that does not carry it. Once the lead is settled, every member is settled with the lead's state and event ID
  (`_settle_members`), and the poller confirms the offset after the last member.
- **file** (ADR-908): the voice message's path, with these differences. Only the size Telegram names is checked before
  the download (`texts.ATTACHMENT_TOO_LARGE`); its texts for a file too large or not fetched are
  `texts.ATTACHMENT_TOO_LARGE` and `texts.ATTACHMENT_NOT_FETCHED`; only a guest with the change `ADR-908` takes it (the
  route `.../orchestrator/telegram/file`, with the file's bytes, its name and media type, its caption and its album),
  an older golden gets `texts.FILES_NOT_YET` once per album; the guest's `request_invalid` (the tool would not attach
  it, nothing was sent) gets `texts.ATTACHMENT_REFUSED`. No transcription runs, so the guest never answers
  `voice_in_progress`, `transcriber_busy` or `transcriber_unavailable` for it. Each item of an album is a message and a
  prompt of its own that names the album: the orchestrator keeps them together (one task with every file).
- the fixed texts go at most once: the update's state is stored first, then the text is sent (`_fixed`). A text that
  fails otherwise is logged and not tried again (a `403` counts a blocked chat; a timeout or a server error may have
  delivered it), and a `401` raises `Revoked` (the poller stops until the record changes). The bot's pause after a
  `429` (`bot.pause_of`, ADR-706 section 6) loses no text: while it holds, an update that would get one is kept
  (`WAIT`, `held`, nothing stored as settled), and a text Telegram refused with `429`, or refused before any request
  for a pause the mirror set meanwhile, was not delivered - the update goes back to `held` and gets its text at a pass
  after the pause. The fixed text of a prompt, a voice message or a file replies to that message
  (`Verdict.message_id`), so a text that comes minutes late is never taken for the answer to a later one.
- every hold of a prompt, a voice message or a file is logged with its reason and pass (`held ... attempt=N
  reason=...`; also a pass inside a voice wait, `voice_wait`, and a keep for the bot's pause, `bot_paused`), and so
  is a settle with a fixed text after it waited, was refused or could not be handed over (`not_delivered`,
  `not_fetched`, `not_kept` or `answered ... reason=...`; "may
  not have arrived" logs `uncertain` with the same fields; the other files of an album answered once log their
  settle without a text, `answered` or, for a file that names nothing to download, `not_fetched`): the reasons are
  fixed words, the session's state and the guest's checked codes (production 2026-12-11: texts were held for minutes
  and ended "not delivered" without a line). Settled means its text was sent, or given up after a failure that
  `send_fixed` logged.

Every hand-over is logged with its outcome: `handed_over ... event_id=` once the guest took it, `handover_refused ...
error= cause=` with the guest's checked codes when it refused it (`_handover_ids`).

The text of an update is never stored or logged; the rows hold IDs and states only.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from agent_runner.billing import pause
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import VOICE_TIMEOUT_S
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.logrepeat import Repeats
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orgs.db import session
from agent_runner.prompts import queue
from agent_runner.prompts.deliver import HOLD_S as PROMPT_HOLD_S
from agent_runner.prompts.deliver import RESUMABLE, Deliverer, deliverer_for
from agent_runner.prompts.resume import RETRY, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import agentinbox, forwarded, linking, media, questions, receipts, store, texts
from agent_runner.telegram.bot import Bot, Revoked
from agent_runner.telegram.client import (
    TEXT_MAX_UNITS,
    FileTooLarge,
    FileUnavailable,
    TelegramClient,
    TelegramError,
    integer,
)
from agent_runner.telegram.store import Poll
from agent_runner.vm import records as vm_records

REFUSE, TEXT_ONLY, START, PROMPT, IGNORE = "refuse", "text_only", "start", "prompt", "ignore"
VOICE, FILES = "voice", "files"
"""A voice message (a prompt whose text the guest transcribes) and a picture or a file (a prompt with the file attached,
ADR-908; a guest without that change answers it with the fixed text that files are not accepted yet, ADR-835)."""
HELP, STATUS = "help", "status"
"""The bridge's own commands of a linked account (ADR-706 section 12): answered with a fixed text, never handed over."""
QUESTION_CLOSED = "question_closed"
"""A vote or a press of a linked account on a question that is no longer open (`questions.CLOSED`, ADR-993): answered
with `texts.QUESTION_CLOSED`, never handed over."""
_COMMAND_RE = re.compile(r"^/(help|status)(?:@([A-Za-z0-9_]{1,64}))?\s*$")
WORKING = frozenset({"prompt_delivering", "working"})
"""The session states of a turn in progress (`/status`)."""
HANDED = frozenset({PROMPT, VOICE, FILES})
"""The verdicts whose update is handed over to the orchestrator."""
TRANSCRIBER_UNAVAILABLE = "transcriber_unavailable"
"""`detail.cause` of the guest's `503 unavailable` when the transcription's call failed (the unit could not be run, did
not start, a child of it was killed or could not be run, the engine could not load its model, it ended with any other
status, or the call's own wait ran out): nothing about the audio is known and nothing was sent, so the update is held
- without an unknown outcome - and handed over again every `VOICE_HOLD_S`, not every `bridge.HOLD_S` (`_hold_voice`),
until `MAX_UNAVAILABLE_HOLDS` such answers in a row settle it with "not delivered". Only for a voice message: the text
route never transcribes, so there the cause is a tool's code like any other, and its `unavailable` an unknown
outcome."""
REFUSED_VOICE = {"untranscribable": texts.UNTRANSCRIBABLE, "voice_too_long": texts.VOICE_TOO_LONG}
"""`detail.cause` of the guest's `request_invalid` for a voice message that is not transcribed (nothing was sent), with
its fixed text."""
FILES_GUEST = guest_features.Change("ADR-908")
"""The guest change that brings the route `.../orchestrator/telegram/file` (`contract_changes/ADR-908.json`): a picture
or a file is handed over only to a guest with it; an older golden answers it with `texts.FILES_NOT_YET`, as before."""
TOO_BIG = "too big"
"""What Telegram's description of a `400` of `getFile` says for a file over its download bound ("file is too big")."""
NOT_FOUND = 404
"""The status of a file Telegram no longer serves (`getFile` or the download of an expired file path): answered like a
`400`, with `texts.NOT_FETCHED` (`_audio`)."""
UNREACHABLE = "unreachable"
"""The error kind of a download that did not reach Telegram or ran out of time (`client.DOWNLOAD_TIMEOUT_S` per read,
`DOWNLOAD_MAX_S` in all): the voice message is not downloaded again before `VOICE_HOLD_S` (`_audio`)."""
SERVICE_FIELDS = frozenset(
    {
        "new_chat_members",
        "left_chat_member",
        "new_chat_title",
        "new_chat_photo",
        "delete_chat_photo",
        "group_chat_created",
        "supergroup_chat_created",
        "channel_chat_created",
        "message_auto_delete_timer_changed",
        "migrate_to_chat_id",
        "migrate_from_chat_id",
        "pinned_message",
        "users_shared",
        "chat_shared",
        "write_access_allowed",
        "proximity_alert_triggered",
        "chat_background_set",
        "video_chat_scheduled",
        "video_chat_started",
        "video_chat_ended",
        "video_chat_participants_invited",
    }
)
"""The fields of a Telegram service message (a member joined or left, a message pinned, a setting changed): nobody
wrote it, so one in a linked account's chat is settled without an answer (`IGNORE`), not answered text-only."""
SETTLED, LINKED, WAIT = "settled", "linked", "wait"
"""The outcomes of `handle` (module docstring)."""
SENT, LATER, DROPPED = "sent", "later", "dropped"
"""The outcomes of `send_fixed`."""
MAX_HOLDS = 60
"""Passes an update waits for the orchestrator without a word (a resume, a start, a guest that is not ready, a hold
after a hand-over) before its chat is told that it is kept (`_park`); the poller offers a held update again after
`bridge.HOLD_S` seconds, a voice message held after its hand-over after `VOICE_HOLD_S` (`_hold_handed`), a kept one
after `bridge.IDLE_S`."""
KEPT_MAX_S = 23 * 3600.0
"""The age at which a message the orchestrator cannot take is given up (`_too_old`): Telegram keeps an unconfirmed
update 24 hours at most, and the hour before gives the chat its text (`texts.NOT_KEPT`) while the update is still
there. The texts name the 23 hours."""
KEPT_LINES = "telegram_kept_lines"
"""The attribute of the daemon's context that holds the `kept` line of each kept update (`agent_runner.logrepeat`: a
message may be kept for hours, offered every `bridge.IDLE_S`)."""
VOICE_IN_PROGRESS = "voice_in_progress"
"""`detail.cause` of the guest's `409 state_conflict` while a former hand-over of the same voice message still
transcribes (`_voice_busy`)."""
VOICE_HOLD_S = 30.0
"""The wait before a voice message held after its hand-over is downloaded and handed over again - the guest still
transcribes it (`VOICE_IN_PROGRESS`) or another one (`TRANSCRIBER_BUSY`), its transcription's call failed
(`TRANSCRIBER_UNAVAILABLE`), a refusal of `KEEP` or an outcome nobody can tell (`_hold_voice`) - and before a
download that did not reach Telegram or ran out of time is tried again (`UNREACHABLE`, `_audio`): no download and no
hand-over of 20 MiB every `bridge.HOLD_S`."""
VOICE_HOLD_MAX_S = VOICE_TIMEOUT_S + VOICE_HOLD_S
"""How long after the first `VOICE_IN_PROGRESS` (or `TRANSCRIBER_BUSY`) since its last hand-over with another outcome a
voice message is kept for it: the former hand-over ends within `guestlink.VOICE_TIMEOUT_S` of its start, which was
before, and one more `VOICE_HOLD_S` gives the hand-over after it its turn. Its passes are `VOICE_HOLD_S` apart, at most
21 in that time. `MAX_HOLDS` does not end it: that bound counts every pass the update had, also those of its holds
before (a guest not ready, a resume), so a voice message that used up its passes there would lose the budget of a
hand-over that still runs; these passes count in the stored `attempts` all the same, which `MAX_VOICE_HOLDS` bounds."""
MAX_VOICE_HOLDS = MAX_HOLDS + math.ceil(VOICE_HOLD_MAX_S / VOICE_HOLD_S)
"""The most passes of an update in all (its stored `attempts`, 0 again once it is kept) before a voice hold tells its
chat that it is kept, whatever its budget in memory says, and before one without a wait is settled: the budget of
`VOICE_HOLD_MAX_S` lives in the daemon's memory and starts anew after a restart, the stored passes do not, so a restart
never makes the hold endless - nor a crash in each pass, which is counted before its download (`_count_pass`): such a
crash loop never reaches a hold, so this is its only bound (81 passes, 80 hand-overs)."""
MAX_UNAVAILABLE_HOLDS = 5
"""The most `TRANSCRIBER_UNAVAILABLE` answers in a row for one voice message (`_VoiceWait.unavailable`) before it is
settled with "not delivered" ("may not have arrived" after an unknown outcome): the poller stops its batch at a held
update, so the owner's later texts wait behind it - 5 failed calls, each at least `VOICE_HOLD_S` apart, rather than
the hours of a kept message. An answer of another kind in between starts the count anew; a restart forgets it."""
TRANSCRIBER_BUSY = "transcriber_busy"
"""`detail.cause` of the guest's `409 state_conflict` while it transcribes another voice message (one at a time):
nothing was sent for this one, so it is held as for `VOICE_IN_PROGRESS` but without an unknown outcome."""
VOICE_WAITS = "telegram_voice_waits"
"""The attribute of the daemon's context that holds the `_VoiceWait` of each update the guest still transcribes."""
ALBUMS = "telegram_file_albums"
"""The attribute of the daemon's context that holds the albums (`media_group_id`) of files or videos answered already
(`_once_per_album`), each with its text."""
EPOCHS = "telegram_owner_epochs"
"""The attribute of the daemon's context that holds each owner's epoch (`_epochs`): how often `forget` dropped what this
daemon kept for the owner."""
ALBUMS_MAX = 256
"""The most albums kept in memory (`ALBUMS`), the oldest dropped first: a Telegram album arrives within seconds."""
KEEP = frozenset({"state_conflict", "not_found"})
"""Refusals of the guest route that leave the update for a later pass (the session is not the claimed running one)."""
NOT_ORCHESTRATOR = "not_orchestrator"
"""`detail.cause` of the guest's `409 state_conflict` when the hub does not name this session as the user's running
hosted orchestrator: kept at once with the "not running" text (`_park`)."""
PROMPT_TAKEN = "prompt_taken"
"""`detail.cause` of the guest's `409 id_conflict`: the hub holds the prompt of this update (module docstring)."""
GUEST = guest_features.Change("ADR-706")
"""The guest change that brings the route `.../orchestrator/telegram` with `prompt_id`
(`contract_changes/ADR-706.json`): an older golden gets no Telegram text."""
VOICE_GUEST = guest_features.Change("ADR-835")
"""The guest change that brings the route `.../orchestrator/telegram/voice` and the transcription
(`contract_changes/ADR-835.json`): an older golden gets no voice message."""
RUNNING = frozenset({"working", "idle"})
ENDED = frozenset({*records.FINAL, "stopping"})
CONNECTING, NOT_CONNECTED = "orchestrator_connecting", "orchestrator_not_connected"
"""What the hub says of the connection of an orchestrator not handed over here (`_connection`): a request of the
owner's browser waits for keys, or nothing is on its way and no pairing of the session is live (no person connected
it - a main session the page "Orchestrator" never opened -, or its pairing expired or was revoked)."""
LIVE = {"open": "pairing_open", "confirmed": "pairing_confirmed", "active": "pairing_active"}
"""The word of each state of a live pairing the hub names in its device view (`_connection`,
`contracts/api/device-session-orchestrator-get.response.json`)."""
OPEN, CONFIRMED, ACTIVE = LIVE["open"], LIVE["confirmed"], LIVE["active"]
CLAIM_MISSING = "pairing_claim_missing"
"""The word of an `active` pairing whose claim the hub stores as `missing` in the session's VM (`pairing.claim` of its
device view, `hub.agent.vm_claim`, ADR-320 section 4): the hub's own measurement that the VM lost the claim it restores
- the only word that answers a text `texts.RECONNECTING` (`_unclaimed`)."""
NO_ROW, OTHER_PAIRING, EXPIRED = "pairing_without_row", "pairing_mismatch", "pairing_expired"
"""The reasons of `texts.NOT_CONNECTED` beside `NOT_CONNECTED` (`_judge`): a live pairing at the hub without a
`runner.orchestrator` row here, one that is not the row's, and a row whose pairing is no longer live at the hub."""
REGISTERED = "registered"
"""The state of a `runner.orchestrator` row whose keys are registered and not handed over yet."""
TERMINAL = "prompt_delivering"
"""The session state of a start whose agent is up and waits for its first prompt: in its terminal when no prompt is
open for it (KONZEPT E-56, `_first_prompt`)."""
FIRST_PROMPT, NO_PROMPT = "first_prompt_delivering", "waiting_in_terminal"
"""The reasons of a session in `TERMINAL` (`_first_prompt`): its first prompt is on its way, or none is."""
OUTCOMES = {
    texts.NOT_RUNNING: "not_running",
    texts.NOT_CONNECTED: "not_connected",
    texts.NOT_APPROVED: "not_approved",
    texts.FIRST_MESSAGE: "first_message",
    texts.NO_CREDIT: "no_credit",
    texts.RECONNECTING: "reconnecting",
    texts.KEPT: "kept",
    texts.KEPT_LAST: "kept_last",
    texts.NOT_KEPT: "not_kept",
}
"""The word of each text of an update whose orchestrator cannot take it: of its log line, and on its row once its chat
got the text (`_tell`, `store.Update.told`)."""
QUIET = frozenset({texts.KEPT, texts.KEPT_LAST, texts.RECONNECTING})
"""The texts that only say a message is kept, not what the owner can do: not sent after another one for the same
message (`_tell`)."""
REASONS = "telegram_kept_reasons"
"""The attribute of the daemon's context that holds the reasons of `reason_now`."""
GATHERS = "telegram_gathers"
"""The attribute of the daemon's context that holds, per owner, the newest update the bridge waits behind
(`gather_wait`) and since when, on the host's monotonic clock."""
GROUPS = "telegram_forwarded_groups"
"""The attribute of the daemon's context that holds, per owner, the hub's `forwarded_group` of its last taken status
(`take_group`), or None once a taken status came without a well-formed one."""
GROUP_FIELD = "forwarded_group"
"""The field of the hub's answer to a status that names how the bridge groups forwarded messages (ADR-911 §2)."""


@dataclass(frozen=True)
class GroupOrder:
    """The hub's `forwarded_group` (ADR-911 §2, E-76: the hub decides both values, the device carries them out)."""

    gap_s: int
    """The most seconds between two messages of one chat, by their Telegram `date`, that still join one group."""
    wait_s: int
    """How long after the `date` of the newest message of a group, or of a text of the user at the end of a batch, the
    bridge waits for more before it hands it over (`gather_wait`)."""


@dataclass(frozen=True)
class Behind:
    """An update that waits behind a kept one (`handle`)."""

    reason: str | None
    """The word of the reason the kept one waits for in this pass (`reason_now`), None when it only waits."""
    chats: dict[int, set[str]]
    """The words each chat got for the messages of this walk (`chats_told`, added to by `_keep_behind`): a chat of
    another linked account gets the reason itself."""
    last: bool
    """Whether it is the last update the bridge sees until the kept one is settled (`client.UPDATE_LIMIT`)."""


@dataclass(frozen=True)
class Verdict:
    action: str
    user_id: int = 0
    chat_id: int = 0
    text: str = field(default="", repr=False)
    """The message text of a `/start` (never in a `repr`)."""
    voice: media.Voice | None = None
    """The voice message of a `VOICE` verdict."""
    album: str | None = None
    """The `media_group_id` of a `FILES` or `TEXT_ONLY` verdict's message, when it belongs to an album (photos and
    files, or videos): its fixed text goes once per album (`_once_per_album`), and a handed-over file names it, so the
    orchestrator keeps the files of one album together (ADR-908)."""
    forwarded: bool = False
    """A `PROMPT` whose text carries forwarded messages (`telegram.forwarded`, ADR-911)."""
    message_id: int = 0
    """The Telegram message of a `PROMPT`, `VOICE` or `FILES` verdict (0 when it names none): it gets the receipt
    reaction once the orchestrator took it (`receipts.mark`), and a fixed text that settles it replies to it
    (`_fixed`)."""
    member_messages: tuple[int, ...] = ()
    """The Telegram messages of the other members of a `PROMPT`'s group (`group`, ADR-911): the orchestrator took them
    with it, so each gets the receipt reaction as well (`_receipts`)."""
    file: media.File | None = None
    """The picture or file of a `FILES` verdict (its caption is `text`, never in a `repr`)."""

    @property
    def download(self) -> media.Voice | media.File | None:
        """What is downloaded right before each hand-over: the voice message or the file (None for a text)."""
        return self.voice if self.voice is not None else self.file


@dataclass(frozen=True)
class _VoiceWait:
    """A voice message the guest still transcribes (`_voice_busy`) or held after its hand-over otherwise
    (`_hold_handed`), on the host's monotonic clock: handed over again not before `next_at`; for the former kept
    until `until` (its `VOICE_HOLD_MAX_S` from the first `VOICE_IN_PROGRESS` or `TRANSCRIBER_BUSY` since its last
    hand-over with another outcome, `budget`)."""

    until: float
    next_at: float
    unknown: bool = True
    """Whether a hand-over of it may still send the prompt (`VOICE_IN_PROGRESS`); not for `TRANSCRIBER_BUSY`."""
    budget: bool = True
    """Whether `until` is the budget of `VOICE_HOLD_MAX_S` (`_voice_busy`); not for the spacing of another hold after
    the hand-over (`_hold_handed`), which `MAX_HOLDS` bounds - the next `VOICE_IN_PROGRESS` starts a new budget."""
    owed: str | None = None
    """The fixed text a voice message is owed after its download or hand-over, kept for the bot's pause
    (`_voice_text`): a later pass sends only that text, without a new download or hand-over (`_act`). Such a wait never
    expires by time; it is dropped when its update settles, at the owner's next update after a record of another bot
    (`handle`), when the owner's bridge stops or the owner retires here (`forget`) or with a restart."""
    unavailable: int = 0
    """The `TRANSCRIBER_UNAVAILABLE` answers in a row the wait follows (`MAX_UNAVAILABLE_HOLDS`)."""
    reason: str | None = None
    """The reason of the settle an owed text belongs to (`_voice_text`): its log line is written once the text went."""


VoiceKey = tuple[str, int | None, int]
"""A voice wait's key: the owner, the bot (`telegram_poll.bot_id`: update IDs are per bot) and the update ID."""


def _voice_waits(context: Any) -> dict[VoiceKey, _VoiceWait]:
    """The `_VoiceWait` of each update by owner, bot and update ID, in this daemon's memory (`VOICE_WAITS`). The
    owner's waits go when the owner's bridge stops or the owner retires here (`forget`). After a restart they are gone:
    a voice message the guest still transcribes starts a new budget, bounded by its stored passes
    (`MAX_VOICE_HOLDS`)."""
    found = getattr(context, VOICE_WAITS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, VOICE_WAITS, found)
    return cast(dict[VoiceKey, _VoiceWait], found)


def _voice_key(item: _Item) -> VoiceKey:
    return (item.owner, item.poll.bot_id, item.update_id)


def _epochs(context: Any) -> dict[str, int]:
    """Each owner's epoch in this daemon's memory (`EPOCHS`; 0 until the first `forget` of the owner)."""
    found = getattr(context, EPOCHS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, EPOCHS, found)
    return cast(dict[str, int], found)


def _current(item: _Item) -> bool:
    """Whether nothing was forgotten for the update's owner since its handling began (`_Item.epoch`): a hand-over that
    still ran when the owner retired here or the owner's bridge stopped (`forget`) keeps nothing in memory afterwards,
    so the forget is never undone."""
    return _epochs(item.context).get(item.owner, 0) == item.epoch


def _keep_wait(item: _Item, wait: _VoiceWait) -> None:
    """Keep `wait` for the update's voice message - unless the owner was forgotten meanwhile (`_current`)."""
    if _current(item):
        _voice_waits(item.context)[_voice_key(item)] = wait


def voice_wait(context: Any, owner: str, bot_id: int | None, update_id: int) -> float:
    """The seconds until the kept update `update_id` of the owner's bot `bot_id` - the one that stopped the poller's
    batch, not yet settled - may be handed over again (0 when it has no wait): the poller offers it after them, not
    after `bridge.HOLD_S`. Only that update's own wait counts: no wait of another bot, of another update or of one
    settled meanwhile. A wait is dropped when its update settles, whatever its verdict then, and the waits of a former
    bot of the owner at the owner's next update (`handle`), and every wait of the owner when the owner's bridge stops
    or the owner retires here (`forget`: its updates are not polled any more); one left behind otherwise is dropped
    once its `until` lies `VOICE_HOLD_MAX_S` behind - but not one that owes a text (`_VoiceWait.owed`), which waits
    for its update however long the bot's pause lasts and goes with the update, the bridge's stop, the owner's
    retirement here or a restart."""
    waits, now = _voice_waits(context), context.host.clock()
    for key in [key for key, wait in waits.items() if wait.owed is None and wait.until + VOICE_HOLD_MAX_S <= now]:
        del waits[key]
    found = waits.get((owner, bot_id, update_id))
    return 0.0 if found is None else max(0.0, found.next_at - now)


@dataclass(frozen=True)
class _Item:
    """One update in hand: the owner's poll, the client of the owner's bot, the update's ID, passes and verdict."""

    context: Any
    poll: Poll
    client: TelegramClient
    update_id: int
    attempts: int
    verdict: Verdict
    prompt_id: str
    """The event ID of the prompt (`prompt_id`, or the one stored with an earlier hand-over); empty for an update that
    is no prompt (`handle` derives it only for one)."""
    unknown: bool = False
    """Once any hand-over of the update had an outcome nobody can tell: its only fixed text is "may not have
    arrived"."""
    owed: str | None = None
    """The text a `/start` kept for the bot's pause is owed (`store.Update.owed`), stored when it was kept."""
    epoch: int = 0
    """The owner's epoch when the update's handling began (`_epochs`): what it keeps in memory afterwards (a voice
    wait, an album answered) is kept only while the owner's epoch is still this one (`_current`)."""
    counted: bool = False
    """Whether this pass was counted in the stored `attempts` before its work started (`_count_pass`, before a voice
    message's download and hand-over): a hold after it (`_keep`) counts no second attempt."""
    members: tuple[int, ...] = ()
    """The update IDs of the other messages of the update's group (`group`, ADR-911), marked with it when it is handed
    over."""
    date: int | None = None
    """The Telegram `date` of the update's message (None for a vote or a press): its age (`_too_old`)."""
    kept: float | None = None
    """The seconds since the update was first kept for an orchestrator that cannot take it (`_park`), None before."""
    told: tuple[str, ...] = ()
    """The words of the texts its chat got for it while it is kept (`_tell`)."""

    @property
    def owner(self) -> str:
        return self.poll.owner_id


def prompt_id(found_bot: Bot, update: Mapping[str, Any], date: int | None = None) -> str:
    """The event ID of the prompt of an update: a UUIDv7 whose millisecond part is the message's `date` (0 without one;
    `date` for an update without a message: the date of the question a vote or a press answers, ADR-993)
    and whose random part is an HMAC of the bot and the update ID under a key derived from the bot's token
    (`Bot.prompt_key`) - every device that holds the token derives the same ID, so the hub refuses a second hand-over of
    one update (module docstring), and nobody without the token can guess it. Only the first hand-over derives it:
    `handle` reuses the ID stored with that hand-over, so a new token of the same bot makes no second prompt while the
    stored row exists. Another device, or this one after a record of another bot dropped the rows (`store.set_record`),
    derives the ID afresh: after a new token it differs (the residual risk of ADR-706 section 4)."""
    found = _message(update)
    if found is not None:
        date = integer(found[0].get("date"))
    message = f"{found_bot.bot_id}:{int(update['update_id'])}".encode()
    digest = hmac.new(found_bot.prompt_key, message, hashlib.sha256).digest()
    return uuid7(max(date or 0, 0) * 1000, digest[:10])


def _message(update: Mapping[str, Any]) -> tuple[Mapping[str, Any], object] | None:
    """The update's message and its text; an `edited_message` never carries a prompt (no text), another kind is None."""
    message, edited = update.get("message"), update.get("edited_message")
    if isinstance(message, Mapping):
        return message, message.get("text")
    if isinstance(edited, Mapping):
        return edited, None
    return None


def _private_person(message: Mapping[str, Any]) -> tuple[int, int] | None:
    """`(user_id, chat_id)` of a message from a person in a private chat, else None."""
    chat, sender = message.get("chat"), message.get("from")
    if not isinstance(chat, Mapping) or chat.get("type") != "private":
        return None
    if not isinstance(sender, Mapping) or sender.get("is_bot") is not False:
        return None
    user_id, chat_id = integer(sender.get("id")), integer(chat.get("id"))
    if user_id is None or chat_id is None:
        return None
    return user_id, chat_id


def classify(update: Mapping[str, Any], bot: Bot, members: Sequence[Mapping[str, Any]] = ()) -> Verdict:
    """What the update is (module docstring); `members` - the other messages of its group (`group`), whose prompt is
    this update's: its text carries all of them (`telegram.forwarded`)."""
    found = _message(update)
    ids = _private_person(found[0]) if found is not None else None
    if found is None or ids is None:  # another update kind, or no person in a private chat
        return Verdict(REFUSE)
    message, text = found
    user_id, chat_id = ids
    # a forwarded `/start` was written by someone else: never a link, and never a wrong code of the user (ADR-911)
    own = not forwarded.is_forward(message)
    if own and isinstance(text, str) and linking.start_argument(text, bot.username) is not None:
        return Verdict(START, user_id, chat_id, text)
    account = bot.account(user_id)
    if account is None or account.chat_id != chat_id:
        return Verdict(REFUSE)
    verdict = _of_account(update, message, text, (user_id, chat_id), bot.username)
    if verdict.action != PROMPT or not (verdict.forwarded or members):
        return verdict
    others = [_message_of(member) for member in members]
    key = forwarded.nonce(bot.prompt_key, bot.bot_id, int(update["update_id"]))
    marks = tuple(found for found in (integer(other.get("message_id")) for other in others) if found)
    composed = forwarded.compose([message, *others], key, with_reply)  # an own text keeps its reply line
    return replace(verdict, text=composed, forwarded=True, member_messages=marks)


def command(text: object, username: str | None) -> str | None:
    """`HELP` or `STATUS` for `/help` or `/status` alone (also `/help@<name>` when `<name>` is the bot's username of the
    record, compared without case as for `/start`), else None: a command with more text, or of another bot, is a
    prompt like any other text."""
    found = _COMMAND_RE.fullmatch(text) if isinstance(text, str) else None
    addressee = None if found is None else found.group(2)
    if found is None or (addressee is not None and (username is None or addressee.casefold() != username.casefold())):
        return None
    return HELP if found.group(1) == "help" else STATUS


def with_reply(message: Mapping[str, Any], text: str) -> str:
    """The prompt's text with the message it replies to (ADR-706 section 12, as nanobot's `_extract_reply_context`):
    the part of it the person quoted (`quote.text`), else its text or caption, in one line `[Reply to ...: ...]` before
    the text - its line breaks and runs of spaces made one space, cut at `client.TEXT_MAX_UNITS` characters (no
    Telegram text is longer). A message of the bot is the orchestrator's, unless it is one of the bridge's own fixed
    texts (`texts.ALL`). A reply to a message without text, or to a forwarded message (`forward_origin`: another person
    wrote it, ADR-706 section 1), is the text alone."""
    reply, quote = message.get("reply_to_message"), message.get("quote")
    if not isinstance(reply, Mapping) or "forward_origin" in reply:
        return text
    whole = reply.get("text") if isinstance(reply.get("text"), str) else reply.get("caption")
    quoted = quote.get("text") if isinstance(quote, Mapping) else None
    if not isinstance(quoted, str) or not quoted.strip():
        quoted = whole
    if not isinstance(quoted, str) or not quoted.strip():
        return text
    line = " ".join(quoted.split())
    if len(line) > TEXT_MAX_UNITS:  # longer than any Telegram text: cut there (nanobot cuts its reply context too)
        line = line[:TEXT_MAX_UNITS] + "…"
    sender = reply.get("from")
    whose = "Reply to"
    if isinstance(sender, Mapping) and sender.get("is_bot") is True:
        whose = "Reply to the bridge" if texts.fixed(whole) else "Reply to the orchestrator"
    return f"[{whose}: {line}]\n\n{text}"


def _of_account(
    update: Mapping[str, Any], message: Mapping[str, Any], text: object, ids: tuple[int, int], username: str | None
) -> Verdict:
    """What a message of a linked account in its own chat is (module docstring)."""
    user_id, chat_id = ids
    message_id = integer(message.get("message_id")) or 0
    if any(name in message for name in SERVICE_FIELDS):
        return Verdict(IGNORE, user_id, chat_id)
    found = message.get("media_group_id")
    album = found if isinstance(found, str) and found else None
    edited = not isinstance(update.get("message"), Mapping)
    if edited or forwarded.is_forward(message):
        # an edit never carries a prompt; a forwarded message, which another person wrote, is a marked block of a
        # prompt (`classify`, ADR-911)
        forward = Verdict(PROMPT, user_id, chat_id, forwarded=True, message_id=message_id)
        return Verdict(TEXT_ONLY, user_id, chat_id, album=album) if edited else forward
    voice = media.voice_of(message)
    if voice is not None:
        return Verdict(VOICE, user_id, chat_id, voice=voice, message_id=message_id)
    if media.has_file(message):  # `file` None: a file of a form Telegram does not send, nothing to download (`_act`)
        caption, file = media.caption_of(message), media.file_of(message)
        return Verdict(FILES, user_id, chat_id, caption, album=album, message_id=message_id, file=file)
    if not isinstance(text, str) or not text.strip():  # a video, a sticker, ...: a video album gets one answer
        return Verdict(TEXT_ONLY, user_id, chat_id, album=album)
    own = command(text, username)  # the bridge's own command, else a prompt with the message it replies to
    return (
        Verdict(own, user_id, chat_id)
        if own is not None
        else Verdict(PROMPT, user_id, chat_id, with_reply(message, text), message_id=message_id)
    )


def _as_start(update: Mapping[str, Any]) -> Verdict:
    """The verdict of a `/start` kept with an owed text (`handle`): it was a `/start` of a person in a private chat when
    it was kept (only `_start` keeps an update with `owed`), and an update never changes, so its sender and chat are
    there."""
    message, text = cast(tuple[Mapping[str, Any], object], _message(update))
    user_id, chat_id = cast(tuple[int, int], _private_person(message))
    return Verdict(START, user_id, chat_id, text if isinstance(text, str) else "")


def _date_of(update: Mapping[str, Any]) -> int | None:
    """The Telegram `date` (Unix seconds) of the update's message, None without one."""
    found = _message(update)
    return integer(found[0].get("date")) if found is not None else None


async def group(
    context: Any, owner: str, bot: Bot, updates: Sequence[Mapping[str, Any]], start: int
) -> list[Mapping[str, Any]]:
    """The other messages of the group whose first message is `updates[start]` (ADR-911 §2), in order; empty when the
    update is handled alone. A group is a run of `PROMPT` messages of one linked account in its chat - its own texts and
    forwarded messages -, each with a higher update ID than the one before and sent at most the hub's `gap_s` after it,
    whose text fits a prompt (`forwarded.fits`), with at least one forwarded message: a run of own texts alone stays one
    prompt per text, as before. Without the hub's `forwarded_group` (`take_group`) no group is formed. A lead handed
    over before (its row holds its event ID) is frozen: it keeps exactly the members marked with that ID at its
    hand-over (`_mark_handed`), whatever the hub's values are now - its text never changes, so no member is ever taken
    out of a prompt that may have arrived (`_frozen`); a lead not handed over yet takes no message another hand-over
    marked. A `/start` kept with an owed text (`store.Update.owed`, handled by `_as_start`) is never part of a group,
    neither its lead nor a member, even when it reads as a prompt now (the bot got another username)."""
    lead = updates[start]
    first = classify(lead, bot)
    if first.action != PROMPT:
        return []
    async with session(context.pool) as conn:
        found = await store.update(conn, owner, int(lead["update_id"]))
        if found is not None and found.owed is not None:  # a kept `/start` (`_as_start`), whatever it reads as now
            return []
        if found is not None and found.event_id is not None:
            return await _frozen(conn, owner, updates[start + 1 :], found.event_id)
        order = _orders(context).get(owner)
        if order is None:
            return []
        members: list[Mapping[str, Any]] = []
        previous = lead
        for candidate in updates[start + 1 :]:
            if not _follows(bot, (first, order), previous, candidate) or not forwarded.fits(
                [_message_of(update) for update in (lead, *members, candidate)], with_reply
            ):
                break
            row = await store.update(conn, owner, int(candidate["update_id"]))
            if row is not None and (row.event_id is not None or row.owed is not None):  # marked, or a kept `/start`
                break
            members.append(candidate)
            previous = candidate
    if first.forwarded or any(classify(member, bot).forwarded for member in members):
        return members
    return []


async def _frozen(
    conn: Any, owner: str, following: Sequence[Mapping[str, Any]], event_id: str
) -> list[Mapping[str, Any]]:
    """The members of a lead handed over before with `event_id` (`group`): the updates right after it whose rows carry
    that event ID (`_mark_handed`), up to the first that does not."""
    members: list[Mapping[str, Any]] = []
    for candidate in following:
        row = await store.update(conn, owner, int(candidate["update_id"]))
        if row is None or row.event_id != event_id:
            break
        members.append(candidate)
    return members


def _message_of(update: Mapping[str, Any]) -> Mapping[str, Any]:
    """The message of an update `classify` judged a `PROMPT` (it has one)."""
    return cast(tuple[Mapping[str, Any], object], _message(update))[0]


def _follows(
    bot: Bot, of: tuple[Verdict, GroupOrder], previous: Mapping[str, Any], candidate: Mapping[str, Any]
) -> bool:
    """Whether `candidate` may follow `previous` in the group of the verdict `of[0]` (`group`): a `PROMPT` of the same
    account (and so of its chat: `classify` takes only the account's own chat), a higher update ID, sent within the
    hub's `gap_s` (`of[1]`; both dates known)."""
    first, order = of
    if int(candidate["update_id"]) <= int(previous["update_id"]):
        return False
    verdict = classify(candidate, bot)
    if verdict.action != PROMPT or verdict.user_id != first.user_id:
        return False
    before, after = _date_of(previous), _date_of(candidate)
    return before is not None and after is not None and 0 <= after - before <= order.gap_s


def gather_wait(context: Any, owner: str, bot: Bot, updates: Sequence[Mapping[str, Any]], last: int) -> float:
    """The seconds the bridge waits before it handles the group (or text) that ends at `updates[last]` (ADR-911 §2):
    while that is the newest update of the batch and a `PROMPT` - a forwarded message or a text of the user, which a
    forwarded message may still follow - until the hub's `wait_s` passed since its Telegram `date` by the device's wall
    clock (the sync runtime's, as `linking` reads it), and at most `wait_s` since the bridge first waited behind it (on
    the monotonic clock, so a wall clock behind Telegram's never holds it longer); 0 for anything else, and without the
    hub's `forwarded_group`. The update it waits behind is kept per owner in this daemon's memory (`GATHERS`), dropped
    when the wait ends and by `forget`; a restart waits at most once more."""
    order = _orders(context).get(owner)
    if order is None or last != len(updates) - 1:  # no group, or a later update of the batch ends it
        return 0.0
    gathers, tail = _gathers(context), updates[last]
    if classify(tail, bot).action != PROMPT:
        gathers.pop(owner, None)
        return 0.0
    key, now = (bot.bot_id, int(tail["update_id"])), float(context.host.clock())
    seen = gathers.get(owner)
    if seen is None or seen[0] != key:
        seen = (key, now)
        gathers[owner] = seen
    date = _date_of(tail)
    # an order comes only with a status the hub took (`take_group`), which needs the sync runtime
    wall = float(cast(Any, runtime(context)).wall())
    by_date = order.wait_s if date is None else date + order.wait_s - wall
    wait = min(seen[1] + order.wait_s - now, by_date)
    if wait <= 0:
        gathers.pop(owner, None)
        return 0.0
    return float(wait)


def take_group(context: Any, owner: str, answer: object) -> None:
    """Keep the hub's `forwarded_group` of a status it took (`bridge._send_locked`, ADR-911 §2, E-76): the hub decides
    the gap and the wait, the device carries them out. Without a well-formed one - an older hub, a value of another
    form - nothing is grouped and nothing waits (`group`, `gather_wait`: every message is a prompt of its own, a
    forwarded one still in its marked block), and the bridge logs `decision_missing` once, until a well-formed one
    comes again."""
    found = answer.get(GROUP_FIELD) if isinstance(answer, Mapping) else None
    gap = integer(found.get("gap_s")) if isinstance(found, Mapping) else None
    wait = integer(found.get("wait_s")) if isinstance(found, Mapping) else None
    orders = _orders(context)
    if gap is not None and wait is not None and gap >= 0 and wait >= 1:
        orders[owner] = GroupOrder(gap, wait)
        return
    if orders.get(owner, ...) is not None:  # never logged for this owner since the last well-formed one
        log_line(context, f"decision_missing owner={owner} field={GROUP_FIELD}")
    orders[owner] = None


def _orders(context: Any) -> dict[str, GroupOrder | None]:
    """Per owner the hub's `forwarded_group` (`GROUPS`)."""
    found = getattr(context, GROUPS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, GROUPS, found)
    return cast(dict[str, GroupOrder | None], found)


def _gathers(context: Any) -> dict[str, tuple[tuple[int, int], float]]:
    """Per owner the update the bridge waits behind (`gather_wait`) and since when (`GATHERS`)."""
    found = getattr(context, GATHERS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, GATHERS, found)
    return cast(dict[str, tuple[tuple[int, int], float]], found)


async def _settle_members(context: Any, owner: str, update_id: int, members: Sequence[Mapping[str, Any]]) -> None:
    """Settle the members of a group with the state and event ID of its lead, which is settled (`handle`)."""
    async with session(context.pool) as conn:
        lead = await store.update(conn, owner, update_id)
        assert lead is not None  # `handle` settles the lead first
        assert lead.state in store.SETTLED
        for member in members:
            await store.mark(conn, owner, int(member["update_id"]), lead.state, event_id=lead.event_id)
    log_line(context, f"forwarded owner={owner} update_id={update_id} members={len(members)} state={lead.state}")


def log_line(context: Any, text: str) -> None:
    """One line of the bridge in the daemon log (`runner.telegram ...`; IDs, kinds and outcomes only, never a text)."""
    context.log.write(f"runner.telegram {text}\n")
    context.log.flush()


async def send_fixed(
    context: Any, owner: str, client: TelegramClient, chat_id: int, text: str, *, reply_to: int = 0
) -> str:
    """One fixed text (module docstring): `SENT` when Telegram took it; `LATER` when it refused it for the bot's pause
    (a `429`, or the pause of one, which raises before any request) - nothing was delivered, and the caller keeps the
    text for a later pass; `DROPPED` for any other failure, which is not tried again (a timeout or a server error may
    have delivered it; a `403` counts a blocked chat). Every failure is logged; a `401` raises `Revoked`. With
    `reply_to` the text replies to that message of the chat (`client.send_message`). A text that sends the owner to a
    page goes with its link at the address of the hub this device is enrolled at (`texts.with_page`)."""
    sync = runtime(context)
    address = None if sync is None else sync.client.origin.base_url
    try:
        await client.send_message(chat_id, texts.with_page(text, address), reply_to=reply_to)
    except TelegramError as error:
        if error.kind == "unauthorized":
            raise Revoked from None
        log_line(context, f"fixed_text_failed owner={owner} kind={error.kind}")
        if error.kind == "rate_limited":
            return LATER
        if error.kind == "forbidden":
            async with session(context.pool) as conn:
                await store.count(conn, owner, blocked=1)
        return DROPPED
    return SENT


async def _mark(context: Any, owner: str, update_id: int, state: str, event_id: str | None = None) -> None:
    async with session(context.pool) as conn:
        await store.mark(conn, owner, update_id, state, event_id=event_id)


async def _settle(context: Any, owner: str, update_id: int, state: str, refused: int = 0) -> bool:
    async with session(context.pool) as conn:
        await store.mark(conn, owner, update_id, state)
        if refused:
            await store.count(conn, owner, refused=refused)
    return True


async def _fixed(item: _Item, state: str, text: str, *, unknown: bool, owed: str | None = None) -> bool:
    """Settle the update `state` with a fixed text: stored first, then sent, so a crash in between sends nothing twice.
    While the bot's pause holds, nothing is stored and the update is kept (`_keep`); a text Telegram did not take for a
    pause (`LATER`: a `429`, or a pause the mirror set after the check - nothing was delivered) keeps it as well. A kept
    update is offered again after the pause and its text sent then: at most once, and none lost to a pause. `unknown`
    stays on the kept row (the "may not have arrived" text), and so does `owed` (the text a kept `/start` is owed).
    The text of a prompt, a voice message or a file replies to its message (`Verdict.message_id`): a text kept for
    minutes ends after later ones were sent, and the person sees which one it concerns (production 2026-12-11: the
    "not delivered" of a text held since 15:28 was taken for the answer to the text of 15:34). A prompt, voice
    message or file kept for the pause logs its hold (`bot_paused`, `_held_for_pause`)."""
    if item.client.paused() > 0:
        _held_for_pause(item)
        return await _keep(item, unknown=unknown, owed=owed)
    await _mark(item.context, item.owner, item.update_id, state)
    try:
        outcome = await send_fixed(
            item.context, item.owner, item.client, item.verdict.chat_id, text, reply_to=item.verdict.message_id
        )
    except Revoked:
        # Telegram refused the token (`401`): nothing was delivered, so the update is kept as it was before (not settled
        # without its text) for the bot's next token, and the bridge sets `token_revoked`
        await _keep(item, unknown=unknown, owed=owed)
        raise
    if outcome == LATER:
        _held_for_pause(item)
        return await _keep(item, unknown=unknown, owed=owed)
    return True


def _held_for_pause(item: _Item) -> None:
    """The hold line of a prompt, voice message or file whose fixed text waits for the bot's pause (`_fixed`); the
    other fixed texts (`/start`, the text-only answer) are no held message of the person and log none."""
    if item.verdict.message_id:
        _held(item, "bot_paused")


async def _answer(item: _Item, text: str, *, owed: str | None = None) -> bool:
    """Settle the update `answered` with a fixed text (`_fixed`); False when it is kept for the bot's pause (with
    `owed` on its row)."""
    return await _fixed(item, store.ANSWERED, text, unknown=False, owed=owed)


async def _final(item: _Item, text: str, reason: str) -> bool:
    """Settle an update with a fixed text, or with "may not have arrived" once any hand-over of it had an unknown
    outcome (`item.unknown`): never a text that says it was not delivered for one that may have arrived. The settle is
    logged with `reason` once the update is settled (`_settled_line`, `_uncertain`)."""
    if item.unknown:
        return await _uncertain(item, reason)
    settled = await _answer(item, text)
    if settled:
        _settled_line(item, _outcome(text), reason)
    return settled


async def _uncertain(item: _Item, reason: str | None = None) -> bool:
    """Settle the update `uncertain` with "may not have arrived" (`_fixed`); False when it is kept for the bot's pause,
    with `unknown` on its row. The log line `uncertain` names the session, the passes and `reason` when one is known."""
    settled = await _fixed(item, store.UNCERTAIN, texts.MAY_NOT_HAVE_ARRIVED, unknown=True)
    if settled:
        named = "" if reason is None else f" reason={reason}"
        log_line(
            item.context,
            f"uncertain owner={item.owner} update_id={item.update_id} session_id={item.poll.session_id}"
            f" attempts={item.attempts + 1}{named}",
        )
    return settled


def _event_id(answer: object) -> str | None:
    found = answer.get("event_id") if isinstance(answer, Mapping) else None
    try:
        return str(uuid.UUID(found)) if isinstance(found, str) else None
    except ValueError:
        return None


async def _start(item: _Item, bot: Bot) -> str:
    """A `/start` (`telegram.linking.on_start`): `LINKED` when it linked an account, `WAIT` when its fixed text must
    wait for the bot's pause, else `SETTLED`.

    While the pause holds, nothing is compared (`WAIT`, nothing stored): the link's texts could not go. A bare `/start`
    of a linked account (Telegram's client sends it when the chat with the bot is opened again) is no link attempt: it
    is settled without an answer, counted neither as a wrong code of the open request nor `refused`. Any other `/start`
    of a linked account that links nothing (a wrong code - still a miss of that sender -, a barred sender, no open
    request) is settled without an answer and not counted `refused`; a stranger's is. A `/start` whose text Telegram
    did not take for a pause set meanwhile is kept (`held`, `_fixed`; no other path keeps a `/start`) with the text it
    is owed (`owed`: the notice of its link, or "link failed"), decided then: at the next pass it is not compared again
    (its request is answered) but gets that text (`_owed`) - whatever the record says by then (a link that failed for an
    account linked before, an account unlinked after its link, a new username of the bot under which the update reads
    as no `/start` of this bot any more, `handle`)."""
    context, owner, verdict = item.context, item.owner, item.verdict
    if item.client.paused() > 0:
        return WAIT
    if item.owed is not None:
        return await _owed(item, item.owed)
    linked = bot.account(verdict.user_id) is not None
    if linked and not linking.start_argument(verdict.text, bot.username):
        await _settle(context, owner, item.update_id, store.ANSWERED)
        return SETTLED
    outcome = await linking.on_start(
        context,
        owner,
        verdict.text,
        verdict.user_id,
        verdict.chat_id,
        username=bot.username,
        bot_id=bot.bot_id,
        linked=linked,
    )
    if outcome == linking.LINKED:
        return LINKED if await _linked(item) else WAIT
    if outcome == linking.FAILED:  # the right code, but the record could not be written: the sender is told once
        return await _owed(item, store.OWED_LINK_FAILED)
    if linked:
        await _settle(context, owner, item.update_id, store.ANSWERED)
    else:
        await _settle(context, owner, item.update_id, store.REFUSED, refused=1)
    return SETTLED


async def _owed(item: _Item, owed: str) -> str:
    """Send the text a `/start` is owed (`_start`): the notice of its link (`store.OWED_NOTICE`, `_linked`), or the
    "link failed" text (`store.OWED_LINK_FAILED`); `WAIT` when it is kept for the bot's pause again, with `owed` on its
    row."""
    if owed == store.OWED_NOTICE:
        return SETTLED if await _linked(item) else WAIT
    return SETTLED if await _answer(item, texts.LINK_FAILED, owed=store.OWED_LINK_FAILED) else WAIT


async def _linked(item: _Item) -> bool:
    """Settle the `/start` that linked its account `answered` and send the account's end-to-end notice once: it is
    recorded only after Telegram took it (`store.noticed`). A notice Telegram did not take for a pause keeps the update
    with the notice owed (`_keep`, False: `_owed` sends it at the next pass, also when the account was unlinked
    meanwhile); one that failed otherwise (`DROPPED`) stays unrecorded and goes at the account's next link."""
    context, owner, verdict = item.context, item.owner, item.verdict
    await _mark(context, owner, item.update_id, store.ANSWERED)
    async with session(context.pool) as conn:
        sent = await store.notice_sent(conn, owner, verdict.user_id)
    if sent:
        return True
    outcome = await send_fixed(context, owner, item.client, verdict.chat_id, texts.NOTICE)
    if outcome == LATER:
        return await _keep(item, owed=store.OWED_NOTICE)
    if outcome == SENT:
        async with session(context.pool) as conn:
            await store.noticed(conn, owner, verdict.user_id)
    return True


async def _prompt(item: _Item) -> bool:
    """Hand a prompt to the orchestrator's session, or answer or keep it by the session's state (module docstring)."""
    deliverer = deliverer_for(item.context)
    if deliverer is None:
        return await _hold(item, reason="no_deliverer")
    async with deliverer.env.transaction() as conn:
        current = await records.get(conn, item.poll.session_id)
        pairing = await orchestrator_store.get(conn, item.poll.session_id)
    if current is None or current.state in ENDED:
        ended = "session_unknown" if current is None else f"session_{current.state}"
        return await _park(item, texts.NOT_RUNNING, ended)
    waiting = await _not_ready(item, deliverer, current, pairing)
    if waiting is not None:
        return waiting
    row = await vm_running(deliverer.env, current)
    if row is None:
        return await _hold(item, reason="vm_not_running")
    if not await guest_features.current_guest(item.context.pool, current.vm_id, _change(item.verdict)):
        return await _older_guest(item)
    return await _hand_over(item, deliverer.env, row)


async def _older_guest(item: _Item) -> bool:
    """A running guest without the change the update needs (an older golden): a text or a voice message is kept, a file
    gets the fixed text of ADR-835 once per album, as before ADR-908 ("may not have arrived" after an unknown outcome
    of a hand-over to a guest that had it). Each is logged with the reason `older_guest`."""
    if item.verdict.file is None:
        return await _hold(item, reason="older_guest")
    if item.unknown:
        return await _uncertain(item, "older_guest")
    settled = await _once_per_album(item, texts.FILES_NOT_YET)
    if settled:
        _settled_line(item, "answered", "older_guest")
    return settled


def _change(verdict: Verdict) -> guest_features.Change:
    """The guest change the hand-over of `verdict` needs: a text, a voice message (ADR-835) or a file (ADR-908)."""
    if verdict.voice is not None:
        return VOICE_GUEST
    return GUEST if verdict.file is None else FILES_GUEST


async def _not_ready(
    item: _Item, deliverer: Deliverer, current: records.LocalSession, pairing: orchestrator_store.Pairing | None
) -> bool | None:
    """The outcome for a session that cannot take the prompt now (not connected, paused, starting, not relaying), else
    None.

    A session waiting in its terminal is answered or kept by `_first_prompt`. A paused or running session without a
    `runner.orchestrator` row, or with a row whose keys are only `registered`, first asks the hub how its
    orchestrator's connection stands (`_hub_word`, `_judge`): one that waiting cannot connect - nothing on its way, a
    pairing that expired, a live pairing that is not this device's, or one that waits for the owner's approval - gets
    its fixed text at once, is kept and is not resumed for it; one whose connection runs (keys on their way, a confirmed
    pairing whose handover comes), or whose answer did not come, is kept with that reason in the log (a paused one is
    resumed); a pairing the hub names `active` for the row goes on to the hand-over. A revoked one
    (`runner.orchestrator` ended) gets `texts.NOT_CONNECTED`, also while the session is paused. A paused session
    (`deliver.RESUMABLE`) is resumed as `prompts.deliver` resumes one (`_resume`); the update is kept meanwhile. One
    whose organization has no credit left gets `texts.NO_CREDIT` at once and is not resumed (`pause.no_credit`)."""
    if current.state == TERMINAL and pairing is None:
        return await _first_prompt(item, current)
    if (pairing is None or pairing.state == REGISTERED) and current.state in RESUMABLE | RUNNING:
        judged, pairing = await _judged(item, current, pairing)
        if judged is not None:
            return judged
    revoked = pairing is not None and pairing.state not in orchestrator_store.RELAYING
    if revoked and current.state in RESUMABLE | RUNNING:  # only its owner connects it again; no session is woken for it
        return await _unconnected(item, texts.NOT_CONNECTED, "pairing_revoked")
    paused = current.state in RESUMABLE
    if paused and pause.no_credit(deliverer.env, current):  # waiting alone does not end it: the chat gets the reason
        return await _unconnected(item, texts.NO_CREDIT, pause.REASON)
    if paused:
        await _resume(item, deliverer)
    if paused or current.state not in RUNNING or pairing is None:  # or starting (one without a row was asked above)
        return await _hold(item, reason=f"session_{current.state}")
    return None


async def _connection(context: Any, session_id: str) -> tuple[str, str | None]:
    """What the hub says of the connection of the session's orchestrator, which only the owner's browser makes (ADR-082
    section 6: the request, the keys, the approval and the handover of the page "Orchestrator"; ADR-320 section 2), with
    the ID of the live pairing it names (`GET /v1/device/sessions/{id}/orchestrator`): `CONNECTING` while it names a
    request the device has to answer with keys (`requested`), the word of the state of the session's live pairing
    (`LIVE`: `open`, `confirmed`, `active`; `CLAIM_MISSING` for an `active` one whose `claim` the hub stores as
    `missing`) with its `pairing_id`, `NOT_CONNECTED` when its view of this session names
    neither; or why it could not tell (`hub_unreachable`, `hub_<code>` of its refusal, `hub_response_invalid` for an
    answer that is no view of this session - another `session_id`, `requested` no boolean, no `pairing`, a pairing
    without its ID or with another state -, `no_runtime` without an enrolled device): only the hub's own word settles
    a text."""
    sync = runtime(context)
    if sync is None:
        return "no_runtime", None
    try:
        view = await sync.client.request("GET", f"/v1/device/sessions/{session_id}/orchestrator")
    except HubRefusal as refusal:
        return f"hub_{refusal.code}", None
    except HubTransportError:
        return "hub_unreachable", None
    return _word_of(view, session_id)


def _word_of(view: Mapping[str, Any], session_id: str) -> tuple[str, str | None]:
    """The hub's word in its device view of the session (`_connection`); `hub_response_invalid` for an answer that is
    no view of this session: kept, never taken for "not connected"."""
    requested, live = view.get("requested"), view.get("pairing")
    if view.get("session_id") != session_id or not isinstance(requested, bool) or "pairing" not in view:
        return "hub_response_invalid", None
    if requested:
        return CONNECTING, None
    if live is None:
        return NOT_CONNECTED, None
    found = live.get("pairing_id") if isinstance(live, Mapping) else None
    state = live.get("state") if isinstance(live, Mapping) else None
    word = LIVE.get(state) if isinstance(state, str) else None
    if not isinstance(found, str) or word is None:
        return "hub_response_invalid", None
    if word == ACTIVE and live.get("claim") == "missing":  # a hub before `claim` names none: `ACTIVE` as before
        return CLAIM_MISSING, found
    return word, found


Row = orchestrator_store.Pairing | None
"""The session's `runner.orchestrator` row (None without one)."""


async def _hub_word(item: _Item, row: Row) -> tuple[str | None, str, Row]:
    """The fixed text and the reason for the session's orchestrator by the hub's word (`_connection`, `_judge`) and the
    session's `runner.orchestrator` row, with the row judged - read again when the hub names a live pairing that is not
    the row's, because a registration whose answer came while the hub was asked writes its row only then
    (`orchestrator.work._register`)."""
    word, live = await _connection(item.context, item.poll.session_id)
    if live is not None and (row is None or row.pairing_id != live):
        async with session(item.context.pool) as conn:
            row = await orchestrator_store.get(conn, item.poll.session_id)
    text, reason = _judge(word, live, row)
    return text, reason, row


async def _judged(item: _Item, current: records.LocalSession, row: Row) -> tuple[bool | None, Row]:
    """The outcome by the hub's word (`_hub_word`) for a paused or running session whose orchestrator is not handed over
    here, with the row judged: its fixed text at once where waiting cannot connect it (`_unconnected`), a running one
    kept with the reason in the log while its connection runs or the hub could not tell; None to go on (`_not_ready`:
    the row's pairing `active` is handed over, a paused session resumed)."""
    text, reason, row = await _hub_word(item, row)
    if text is not None:
        return await _unconnected(item, text, reason), row
    if reason in (ACTIVE, CLAIM_MISSING) or current.state not in RUNNING:
        return None, row
    return await _hold(item, reason=reason), row


def _judge(word: str, live: str | None, row: orchestrator_store.Pairing | None) -> tuple[str | None, str]:
    """`(text, reason)` for a text to a session whose orchestrator is not handed over here, by the hub's word on its
    connection (`_connection`: `word`, and `live`, the ID of the live pairing it names) and the session's
    `runner.orchestrator` row; `text` None when waiting can still connect it (the reason is logged with the hold) or,
    for `ACTIVE` of the row's own pairing, when the hand-over may go on:

    - nothing on its way and no live pairing (`NOT_CONNECTED`): `texts.NOT_CONNECTED` - nobody connected it, or the
      row's pairing expired unapproved or unclaimed (`EXPIRED`): only the page "Orchestrator" asks for new keys;
    - a request that waits for keys (`CONNECTING`), or no word of the hub: kept;
    - a live pairing without a row here (`NO_ROW`) or another than the row's (`OTHER_PAIRING`): `texts.NOT_CONNECTED`
      - this device registered no such keys, so it never hands that pairing over (`orchestrator.work.handover`,
      `not_ours`) and never relays for it; the row is not restored from the hub's word (the hub is untrusted, and its
      device view carries no proof that this device registered the pairing), and the page connects the orchestrator
      anew once that pairing is no longer live;
    - the row's own pairing `open` (`OPEN`): `texts.NOT_APPROVED` - only the owner's browser approves it;
    - `confirmed` (`CONFIRMED`): kept - the owner approved it and its handover comes (claimed within
      `ORCHESTRATOR_CLAIM_SECONDS` of the hub, else it is closed and answered `EXPIRED`);
    - `active` (`ACTIVE`, or `CLAIM_MISSING` when the hub stores its claim as missing in the VM): the hand-over goes on
      (the guest is the judge)."""
    if word == NOT_CONNECTED:
        return texts.NOT_CONNECTED, NOT_CONNECTED if row is None else EXPIRED
    if live is None:  # keys on their way, or the hub could not tell
        return None, word
    if row is None:
        return texts.NOT_CONNECTED, NO_ROW
    if row.pairing_id != live:
        return texts.NOT_CONNECTED, OTHER_PAIRING
    return (texts.NOT_APPROVED, OPEN) if word == OPEN else (None, word)


async def _prompt_open(item: _Item, current: records.LocalSession) -> bool:
    """Whether a first prompt is on its way to the session: a prompt of the runner's queue open for it (`queue.OPEN`),
    or one of its task stored within `deliver.HOLD_S` whose routing is still on its way (`queue.unrouted_recent`, as a
    wake and the platform's notices give way to it)."""
    async with session(item.context.pool) as conn:
        if item.poll.session_id in await queue.sessions_with_open_rows(conn):
            return True
        return await queue.unrouted_recent(conn, current.task_id, PROMPT_HOLD_S)


async def _first_prompt(item: _Item, current: records.LocalSession) -> bool:
    """A session in `TERMINAL` without a row: kept while its first prompt is on its way (`FIRST_PROMPT`, a short step of
    its start, logged; `_prompt_open`); without one it waits in its terminal (`NO_PROMPT`, KONZEPT E-56) - its
    orchestrator cannot be connected before it runs (`orchestrator.work.fit`, the hub's `not_running`), nothing makes it
    run but a prompt of the web client, and no Telegram text can become one: `texts.FIRST_MESSAGE` at once, not
    `texts.KEPT` after `MAX_HOLDS` silent passes."""
    if await _prompt_open(item, current):
        return await _hold(item, reason=FIRST_PROMPT)
    return await _unconnected(item, texts.FIRST_MESSAGE, NO_PROMPT)


async def _unconnected(item: _Item, text: str, reason: str) -> bool:
    """The orchestrator of the session cannot take a text and this device cannot change that (`_judge`,
    `_first_prompt`): no text can become a prompt (only its tool signs one, ADR-706 section 4), so the chat gets `text`
    at once - what to do -, the session is not woken for it, and the update is kept until it can be handed over
    (`_park`)."""
    return await _park(item, text, reason)


async def _park(item: _Item, text: str, reason: str, *, unknown: bool = False) -> bool:
    """Keep an update whose orchestrator cannot take it now, however long that lasts, and tell its chat (`_tell`); False
    (the poller offers it again after `bridge.IDLE_S`, and the message is handed over as soon as it can be). The
    message itself stays at Telegram, whose offset is not confirmed: the row holds IDs, times and words only. A repeat
    after a hand-over with an unknown outcome (`unknown`) carries the same event ID, so the hub refuses a second
    prompt. Only the message's age ends it (`_too_old`): `texts.NOT_KEPT`, or "may not have arrived" after an unknown
    outcome. A voice message or a file this pass downloaded is spaced (`_space`)."""
    unknown = unknown or item.unknown
    if _too_old(item):
        return await _final_handed(replace(item, unknown=unknown), texts.NOT_KEPT, reason)
    if item.counted:
        former = _voice_waits(item.context).get(_voice_key(item))
        _space(item, unknown=unknown, unavailable=0 if former is None else former.unavailable)
    async with session(item.context.pool) as conn:
        await store.park(conn, item.owner, item.update_id, unknown=unknown)
    _kept_line(item, reason)
    if text not in QUIET:
        _reasons(item.context)[item.owner] = OUTCOMES[text]
    await _tell(item, text)
    return False


def _reasons(context: Any) -> dict[str, str]:
    """Per owner the word of the reason `_park` gave the kept update in this pass (`REASONS`)."""
    found = getattr(context, REASONS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, REASONS, found)
    return cast(dict[str, str], found)


def reason_now(context: Any, owner: str) -> str | None:
    """`Behind.reason`: why the owner's kept update waits as `handle` judged it last, not a reason it had before."""
    return _reasons(context).get(owner)


def _too_old(item: _Item) -> bool:
    """Whether the message reached `KEPT_MAX_S`, by its Telegram `date` and the wall clock of the device's sync runtime
    (as `gather_wait` reads it); an update without a date (a vote, a press) by the time it has been kept."""
    sync = runtime(item.context)
    if item.date is None or sync is None:
        return (item.kept or 0.0) >= KEPT_MAX_S
    return float(sync.wall()) - item.date >= KEPT_MAX_S


async def _tell(item: _Item, text: str) -> bool:
    """Send the text of a kept update as a reply to its message: each text once per message, and one that only says it
    is kept (`QUIET`) not after any other. Recorded first, then sent, and taken back when Telegram did not take it (the
    bot's pause, a refused token), so it goes at a later pass; while the pause holds nothing is tried. Whether the text
    went now."""
    word = OUTCOMES[text]
    if word in item.told or (text in QUIET and item.told) or item.client.paused() > 0:
        return False
    context, owner, verdict = item.context, item.owner, item.verdict
    await _told(item, word, sent=True)
    try:
        outcome = await send_fixed(context, owner, item.client, verdict.chat_id, text, reply_to=verdict.message_id)
    except Revoked:
        await _told(item, word, sent=False)
        raise
    if outcome == LATER:
        await _told(item, word, sent=False)
    return outcome != LATER


async def _told(item: _Item, word: str, *, sent: bool) -> None:
    async with session(item.context.pool) as conn:
        await store.tell(conn, item.owner, item.update_id, word, sent=sent)


async def _keep_behind(item: _Item, behind: Behind) -> bool:
    """Keep a message that waits behind a kept one (`handle`): never handed over before it, told once that it is kept,
    and recorded with the reasons its chat got already (`Behind.chats`), so the same one is not told again for each. A
    chat of another linked account that did not get the reason of now (`Behind.reason`) gets it, with its link, instead
    of the "kept" text: it says that the message is kept as well, so that text is recorded with it once it went."""
    quiet = {OUTCOMES[text] for text in QUIET}
    chat = behind.chats.setdefault(item.verdict.chat_id, set())
    chat.update(item.told)
    words = sorted(chat - quiet)
    if item.kept is None or not set(words) <= set(item.told):
        async with session(item.context.pool) as conn:
            await store.park(conn, item.owner, item.update_id, told=words)
    _kept_line(item, "behind_kept")
    if behind.reason is not None and behind.reason not in chat:
        reason = next(text for text, word in OUTCOMES.items() if word == behind.reason)
        if await _tell(replace(item, told=()), reason):
            await _told(item, OUTCOMES[texts.KEPT], sent=True)
            chat.add(behind.reason)
    elif not quiet & set(item.told):
        await _tell(replace(item, told=()), texts.KEPT_LAST if behind.last else texts.KEPT)
    return False


async def _verdict_now(
    context: Any, poll: Poll, bot: Bot, update: Mapping[str, Any], members: Sequence[Mapping[str, Any]]
) -> Verdict:
    """The verdict of an update, also of a vote or a press (`_answered`)."""
    answer = await _answered(context, poll, bot, update)
    return classify(update, bot, members) if answer is None else _verdict(answer)


async def chats_told(
    context: Any, poll: Poll, bot: Bot, update: Mapping[str, Any], told: Sequence[str]
) -> dict[int, set[str]]:
    """`Behind.chats` at the start of a walk: the chat of the kept update with the words it got."""
    return {(await _verdict_now(context, poll, bot, update, ())).chat_id: set(told)}


async def tell_last(
    context: Any,
    poll: Poll,
    bot: Bot,
    client: TelegramClient,
    update: Mapping[str, Any],
    *,
    members: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Tell the chat of `update`, the last message kept of a full answer (`client.UPDATE_LIMIT`), that later ones get no
    word until then (`texts.KEPT_LAST`), once and also after its "kept" text: updates the bridge answered itself
    end the answer, so that message was not the last one when its own text went (`Behind.last`)."""
    owner, update_id = poll.owner_id, int(update["update_id"])
    async with session(context.pool) as conn:
        found = await store.update(conn, owner, update_id)
    if found is None or found.kept is None or OUTCOMES[texts.KEPT_LAST] in found.told:
        return
    verdict = await _verdict_now(context, poll, bot, update, members)
    if _for_orchestrator(verdict):
        await _tell(_Item(context, poll, client, update_id, found.attempts, verdict, ""), texts.KEPT_LAST)


def _kept_lines(context: Any) -> Repeats:
    """The `kept` lines of this daemon (`KEPT_LINES`)."""
    found = getattr(context, KEPT_LINES, None)
    if not isinstance(found, Repeats):
        found = Repeats(lambda line: log_line(context, line), context.host.clock)
        setattr(context, KEPT_LINES, found)
    return found


def _kept_line(item: _Item, reason: str) -> None:
    """The log line of a kept update: once per reason, then counted (`logrepeat`)."""
    line = f"kept owner={item.owner} update_id={item.update_id} session_id={item.poll.session_id} reason={reason}"
    _kept_lines(item.context).say(_voice_key(item), line)


async def _unclaimed(item: _Item) -> bool | None:
    """The guest refused a hand-over with `state_conflict` and no cause, or `not_found` (its orchestrator is not
    claimed): the outcome when the hub's word says waiting cannot claim it (`_hub_word`: the pairing of the session's
    row expired or is not this device's), or `texts.RECONNECTING` when the hub names the row's own pairing `active`
    and its claim in the session's VM `missing` (`CLAIM_MISSING`: the hub measured the VM's claim lost and restores
    it), each told once and kept; else None (held as before, `KEEP`) - also for an `active` pairing whose claim the hub
    does not store as missing (the first claim of a handover still running, a claim that failed, a hub before the
    field): only the hub's measurement says that the VM lost the claim (ADR-820)."""
    async with session(item.context.pool) as conn:
        row = await orchestrator_store.get(conn, item.poll.session_id)
    text, reason, _row = await _hub_word(item, row)
    if text is None and reason == CLAIM_MISSING:
        text = texts.RECONNECTING
    return None if text is None else await _unconnected(item, text, reason)


async def _resume(item: _Item, deliverer: Deliverer) -> None:
    """Resume the paused session as `prompts.deliver` resumes one, with the reason `records.TELEGRAM_WAKE` (once its
    agent is ready the journal makes it `idle`, as for a session woken for a terminal): not while its backoff runs
    (`backing_off`), under the delivery's lock with the session read again there (a delivery or a wake may have resumed
    it since: no second resume), only while it is still `deliver.RESUMABLE` and `pause.deferred` does not hold it (its
    organization's credit is used up or a model pause holds it: it stays paused). A resume that answers `retry` backs
    off (`Deliverer.backoff`); a later pass resumes it again once the backoff ran out. A `resuming` session is resumed
    only while the resumer counts a failed attempt for it (`Resumer.attempts`: a `retry` after its `resuming`
    transition, of whichever path, cleared by every resume that went through or failed); otherwise its agent is still
    starting after a resume that went through. After a restart of the daemon that count is gone: such a session is no
    longer resumed by the bridge, and the update is kept until a prompt delivery of the hub resumes it."""
    session_id = item.poll.session_id
    if deliverer.backing_off(session_id):
        return
    async with deliverer.wanting(session_id):  # a text waits: the lock's holders give way, as to a prompt delivery
        async with deliverer.env.transaction() as conn:
            latest = await records.get(conn, session_id)
        if latest is None or latest.state not in RESUMABLE or pause.deferred(deliverer.env, latest):
            return
        if latest.state == "resuming" and not deliverer.resumer.attempts.get(session_id):
            return
        # `TELEGRAM_WAKE`: no prompt of the runner's queue follows this resume, so the journal makes the session `idle`
        # once its resumed agent is ready and a later pass hands the text over (without it the session stayed
        # `resuming` and every text ended "not delivered")
        outcome = await deliverer.resumer.resume(latest, reason=records.TELEGRAM_WAKE)
        if outcome == RETRY:
            deliverer.backoff(session_id)
    log_line(item.context, f"resume owner={item.owner} session_id={session_id} outcome={outcome}")


async def _hand_over(item: _Item, env: SessionEnv, row: vm_records.VmRow) -> bool:
    """Store `delivering`, then let the guest sign the text as a prompt of its own task (module docstring); a voice
    message is downloaded first and handed over for its transcription - not before the `_VoiceWait.next_at` of a former
    hand-over the guest still transcribes (kept without a download meanwhile), and only once this pass is counted in
    the stored `attempts` (`_count_pass`)."""
    voice, downloaded = item.verdict.voice, item.verdict.download
    audio = b""
    waiting = _voice_waits(item.context).get(_voice_key(item))
    if downloaded is not None:
        item, fetched = await _voice_audio(item, downloaded, waiting)
        if isinstance(fetched, bool):
            return fetched
        audio = fetched
    # the event ID is stored with the first hand-over and reused by every later one (`handle`)
    await _mark_handed(item)
    session_id = item.poll.session_id
    try:
        async with await env.client(row) as guest:
            answer = await _send(guest, item, session_id, audio)
    except GuestRefused as refused:
        cause = "" if refused.cause is None else f" cause={refused.cause}"
        log_line(item.context, f"handover_refused {_handover_ids(item)} error={refused.error}{cause}")
        busy = refused.error == "state_conflict" and refused.cause in (VOICE_IN_PROGRESS, TRANSCRIBER_BUSY)
        if voice is not None and busy:
            unknown = refused.cause == VOICE_IN_PROGRESS
            return await _voice_busy(item, waiting, unknown=unknown, reason=_refusal_reason(refused))
        return await _refused(item, refused, waiting)
    except (GuestError, RunnerError) as error:
        log_line(item.context, f"deliver_unknown owner={item.owner} error={type(error).__name__}")
        return await _hold_handed(item, unknown=True, reason="deliver_unknown")
    except Exception as exc:  # an outcome nobody can tell: handed over again with the same event ID
        log_line(item.context, f"deliver_error owner={item.owner} error={type(exc).__name__}")
        return await _hold_handed(item, unknown=True, reason="deliver_error")
    await _mark(item.context, item.owner, item.update_id, store.ACCEPTED, _event_id(answer))
    log_line(item.context, f"handed_over {_handover_ids(item)} event_id={_event_id(answer)}")
    await _receipts(item)
    return True


def _handover_ids(item: _Item) -> str:
    """The IDs of a hand-over's log lines (`handed_over`, `handover_refused`): owner, update, session and pass - the
    guest's refusal adds its checked codes (`GuestRefused`), never a text."""
    return (
        f"owner={item.owner} update_id={item.update_id} session_id={item.poll.session_id} attempt={item.attempts + 1}"
    )


async def _receipts(item: _Item) -> None:
    """The receipt reaction on the update's message and on every member of its group (`Verdict.member_messages`): the
    orchestrator took all of them in one prompt (`receipts.mark`)."""
    for message_id in (item.verdict.message_id, *item.verdict.member_messages):
        await receipts.mark(item.context, item.owner, item.client, item.verdict.chat_id, message_id)


async def _mark_handed(item: _Item) -> None:
    """Store the update `delivering` with its event ID, and so the members of its group (`_Item.members`), which
    freezes the group (`group`)."""
    async with session(item.context.pool) as conn:
        for update_id in (item.update_id, *item.members):
            await store.mark(conn, item.owner, update_id, store.DELIVERING, event_id=item.prompt_id)


async def _send(guest: Any, item: _Item, session_id: str, data: bytes) -> dict[str, Any]:
    """The guest's answer to the hand-over of a text, a voice message (`data`: its audio) or a picture or file (`data`:
    its bytes, with its name, media type, caption and album, ADR-908)."""
    verdict = item.verdict
    if verdict.voice is not None:
        return cast(dict[str, Any], await guest.orchestrator_telegram_voice(session_id, data, item.prompt_id))
    if verdict.file is not None:
        found = verdict.file
        album = media.album_label(verdict.album)
        described = {"name": found.name, "type": found.type, "caption": verdict.text, "album": album}
        return cast(dict[str, Any], await guest.orchestrator_telegram_file(session_id, data, described, item.prompt_id))
    return cast(dict[str, Any], await guest.orchestrator_telegram(session_id, verdict.text, item.prompt_id))


async def _voice_audio(
    item: _Item, voice: media.Voice | media.File, waiting: _VoiceWait | None
) -> tuple[_Item, bytes | bool]:
    """The item of this pass and the audio for a hand-over of a voice message (`_audio`), or the update's outcome: kept
    without a download while its wait lasts (`_VoiceWait.next_at`: a hold after a hand-over, or after a download that
    did not reach Telegram or ran out of time) and while the bot's pause after a `429` holds (the client would ask
    Telegram for nothing: no download is tried and no pass counted); else the pass is counted before the download
    (`_count_pass`, the item returned says so). A downloaded voice message is handed over anew, so its wait is dropped
    here; `_voice_busy` puts it back, with its first budget, if that former hand-over still runs. (A wait that owes a
    text never gets here: `_voice_prompt` sends that text first.) Both keeps log their hold (`voice_wait`,
    `bot_paused`)."""
    if waiting is not None and item.context.host.clock() < waiting.next_at:
        _held(item, "voice_wait")
        return item, await _keep(item, unknown=waiting.unknown)
    if item.client.paused() > 0:
        _held(item, "bot_paused")
        return item, await _keep(replace(item, counted=True))  # `counted`: this pass counts no attempt
    item = await _count_pass(item)
    fetched = await _audio(item, voice)
    if not isinstance(fetched, bool):
        _voice_waits(item.context).pop(_voice_key(item), None)
    return item, fetched


def _fetch_texts(item: _Item) -> tuple[str, str]:
    """The "too large" and "could not be fetched" texts of the update: a voice message's, or a file's (ADR-908; its
    failed downloads are logged as `file_download_failed`, a voice message's as `voice_download_failed`)."""
    if item.verdict.file is not None:
        return texts.ATTACHMENT_TOO_LARGE, texts.ATTACHMENT_NOT_FETCHED
    return texts.FILE_TOO_LARGE, texts.NOT_FETCHED


async def _audio(item: _Item, voice: media.Voice | media.File) -> bytes | bool:
    """The audio of a voice message (`media.fetch`), or the outcome of the update when it cannot be had (module
    docstring): nothing was handed over for this attempt, so a failure keeps the update without an unknown outcome -
    one that did not reach Telegram or ran out of time (`unreachable`, which may have taken the download's whole
    `DOWNLOAD_MAX_S`) not downloaded again before `VOICE_HOLD_S` (`_hold_voice`), still bounded by `MAX_HOLDS`, after
    which a download that failed in the last pass (a server error, a `429`, `unreachable`) gets `texts.NOT_FETCHED`. A
    failed download hands nothing over, so it keeps the count of `TRANSCRIBER_UNAVAILABLE` answers in a row the wait
    carries (`_unavailable`) - `unreachable` as a server error or a `429`. A fixed text kept for the bot's pause is owed
    (`_voice_text`): no new download for it. Every settle here is logged with the download's reason
    (`download_too_large`, `download_file_unavailable`, `download_<kind>`)."""
    too_large, not_fetched = _fetch_texts(item)
    label = "voice_download_failed" if item.verdict.voice is not None else "file_download_failed"
    try:
        return await media.fetch(item.client, voice)
    except FileTooLarge:
        return await _voice_text(item, too_large, reason="download_too_large")
    except FileUnavailable:  # Telegram names no file to download: asking again gives the same answer
        log_line(item.context, f"{label} owner={item.owner} kind=file_unavailable")
        return await _voice_text(item, not_fetched, reason="download_file_unavailable")
    except TelegramError as error:
        if error.kind == "unauthorized":
            raise Revoked from None
        log_line(item.context, f"{label} owner={item.owner} kind={error.kind}")
        if error.kind == "bad_request" or error.status == NOT_FOUND:
            too_big = TOO_BIG in (error.description or "").lower()
            text = too_large if too_big else not_fetched
            return await _voice_text(item, text, reason="download_too_large" if too_big else f"download_{error.kind}")
        former = _voice_waits(item.context).get(_voice_key(item))
        failed = former.unavailable if former is not None else 0  # handed nothing over: the count in a row goes on
        return await _hold_voice(
            item,
            reason=f"download_{error.kind}",
            spaced=error.kind == UNREACHABLE,
            final=not_fetched,
            unavailable=failed,
        )


async def _voice_busy(item: _Item, former: _VoiceWait | None, *, unknown: bool, reason: str) -> bool:
    """The guest transcribes now: a former hand-over of this voice message (`VOICE_IN_PROGRESS`, `unknown`: it may still
    send the prompt) or another voice message (`TRANSCRIBER_BUSY`: nothing was sent for this one). Kept without a text,
    and neither downloaded nor handed over again before `VOICE_HOLD_S` passed (`_hand_over`, `voice_wait`). Its budget
    is `VOICE_HOLD_MAX_S` from the first such refusal since its last hand-over with another outcome (`former` without
    a budget, or none after a restart); `MAX_HOLDS` does not end it, but its passes count in the stored `attempts` (a
    later hold of another kind ends sooner for them), and `MAX_VOICE_HOLDS` bounds them all (a restart forgets the
    budget, not the passes). Once either ran out the chat is told that the message is kept, and it is handed over again
    until its age ends it (`_park`; the same event ID, so nothing arrives twice). `reason` (the guest's refusal) goes
    into the log lines (`_held`, `_kept_line`)."""
    now = item.context.host.clock()
    until = now + VOICE_HOLD_MAX_S if former is None or not former.budget else former.until
    unknown = unknown or item.unknown
    if now >= until or item.attempts + 1 >= MAX_VOICE_HOLDS:
        return await _park(item, texts.KEPT, reason, unknown=unknown)
    _keep_wait(item, _VoiceWait(until=until, next_at=now + VOICE_HOLD_S, unknown=unknown))
    _held(item, reason)
    return await _keep(item, unknown=unknown)


async def _voice_text(item: _Item, text: str, *, unknown: bool = False, reason: str | None = None) -> bool:
    """Settle a voice message with a fixed text after its download or hand-over: "may not have arrived" once any
    hand-over of it had an unknown outcome (`unknown` now, or on its row), else `text` (`_fixed`). A text kept for the
    bot's pause is owed: a wait without a budget carries it (`_VoiceWait.owed`), so the next pass sends only that text
    (`_act`) - no new download or hand-over, however long the pause lasts; so is one Telegram refused for the token
    (`401`, `Revoked`: kept for the bot's next token). Settled, the update's wait is dropped. With `reason` (a settle
    after the update waited or was refused) a settle with `text` is logged (`_settled_line`; "may not have arrived"
    logs its own line, `_uncertain`)."""
    unknown = unknown or item.unknown
    now = item.context.host.clock()
    owed = _VoiceWait(until=now, next_at=now, unknown=unknown, budget=False, owed=text, reason=reason)
    try:
        settled = await (_uncertain(item, reason) if unknown else _answer(item, text))
    except Revoked:
        _keep_wait(item, owed)
        raise
    if settled:
        _voice_waits(item.context).pop(_voice_key(item), None)
        if reason is not None and not unknown:
            _settled_line(item, _outcome(text), reason)
    else:
        _keep_wait(item, owed)
    return settled


async def _hold_voice(
    item: _Item,
    *,
    reason: str,
    unknown: bool = False,
    spaced: bool = False,
    final: str = texts.NOT_DELIVERED,
    unavailable: int = 0,
) -> bool:
    """`_hold` for a voice message after its download or hand-over: with `spaced` neither downloaded nor handed over
    again before its wait ran out (`_space`). After `MAX_HOLDS` passes, and at once when it is kept already, it is kept
    with a word to its chat (`_park`) - but not when its download failed (`final` `texts.NOT_FETCHED`, `_audio`):
    Telegram does not give the file, so that text settles it after `MAX_HOLDS` passes (`_voice_text`: "may not have
    arrived" after an unknown outcome; owed when kept for the bot's pause). `unavailable` is the count of
    `TRANSCRIBER_UNAVAILABLE` answers in a row the wait carries (`_refused`; `_audio` passes it on for a failed
    download, which hands nothing over); any other hold starts it anew. Every hold is logged with `reason` (`_held`,
    `_kept_line`)."""
    unknown = unknown or item.unknown
    last = item.attempts + 1 >= MAX_HOLDS
    if last and final != texts.NOT_DELIVERED:
        return await _voice_text(item, final, unknown=unknown, reason=reason)
    if spaced:
        _space(item, unknown=unknown, unavailable=unavailable)
    if final == texts.NOT_DELIVERED and (last or item.kept is not None):
        return await _park(item, texts.KEPT, reason, unknown=unknown)
    _held(item, reason)
    return await _keep(item, unknown=unknown)


def _space(item: _Item, *, unknown: bool, unavailable: int) -> None:
    """Neither download nor hand over the voice message or file again before `VOICE_HOLD_S` - a kept one before the time
    it has been kept so far, `VOICE_HOLD_MAX_S` at most: up to 20 MiB are not fetched every 30 seconds for hours, and
    the wait never doubles the time the message waited (a wait without a budget, `voice_wait`). A wait with a budget
    that is there already (`_voice_busy`: a download that failed while a former hand-over may still run) keeps its
    budget and its unknown outcome; only its next pass moves, so a failed download never starts the budget anew."""
    now = item.context.host.clock()
    wait = min(max(VOICE_HOLD_S, item.kept or 0.0), VOICE_HOLD_MAX_S)
    existing = _voice_waits(item.context).get(_voice_key(item))
    if existing is not None and existing.budget:
        _keep_wait(item, replace(existing, next_at=now + wait, unavailable=unavailable))
        return
    _keep_wait(
        item,
        _VoiceWait(until=now + wait, next_at=now + wait, unknown=unknown, budget=False, unavailable=unavailable),
    )


async def _hold_handed(item: _Item, *, reason: str, unknown: bool = False) -> bool:
    """Keep an update after its hand-over (`_hold`): a voice message - downloaded for that hand-over - is held as any
    other update, by `MAX_HOLDS`, but neither downloaded nor handed over again before `VOICE_HOLD_S` (`_hold_voice`),
    so up to 20 MiB are not downloaded every `bridge.HOLD_S`: after a refusal of `KEEP` and an outcome nobody can tell
    (`unknown`). (The guest's `TRANSCRIBER_UNAVAILABLE` is held by `_hold_voice` directly, with its count in a row,
    `_refused`.) A picture or a file (ADR-908) is held as a voice message: it is downloaded for each hand-over too.
    `reason` goes into the log lines of the hold and the settle."""
    if item.verdict.download is not None:
        return await _hold_voice(item, reason=reason, unknown=unknown, spaced=True)
    return await _hold(item, unknown=unknown, reason=reason)


def _refusal_reason(refused: GuestRefused) -> str:
    """The guest's refusal as a hold reason of the log (`guest_<error>`, with `_<cause>` when it names one); both are
    codes `GuestRefused` checked (anything else is `unknown` or no cause), so a guest writes nothing else into the
    log."""
    return f"guest_{refused.error}" + ("" if refused.cause is None else f"_{refused.cause}")


async def _final_handed(item: _Item, text: str, reason: str) -> bool:
    """`_final` after a hand-over, its settle logged with `reason` (the guest's refusal); the text of a voice message
    or a file kept for the bot's pause is owed (`_voice_text`)."""
    if item.verdict.download is not None:
        return await _voice_text(item, text, reason=reason)
    return await _final(item, text, reason)


async def _refused(item: _Item, refused: GuestRefused, former: _VoiceWait | None = None) -> bool:
    """The outcome of a refusal of the guest (module docstring); `former` is the voice message's wait before this
    hand-over (`_unavailable`)."""
    if refused.error == "state_conflict" and refused.cause == NOT_ORCHESTRATOR:  # the hub names no running orchestrator
        return await _park(item, texts.NOT_RUNNING, _refusal_reason(refused))
    # handed over before: by this device after a lost answer, or by another device that served the bot
    if refused.error == "id_conflict" and refused.cause == PROMPT_TAKEN:
        await _mark(item.context, item.owner, item.update_id, store.ACCEPTED, item.prompt_id)
        await _receipts(item)
        return True
    if refused.error in KEEP:
        # not claimed in the VM (`state_conflict` without a cause, `not_found`): the hub's word tells whether it can be
        unclaimed = await _unclaimed(item) if refused.error == "not_found" or refused.cause is None else None
        return unclaimed if unclaimed is not None else await _hold_handed(item, reason=_refusal_reason(refused))
    voice = item.verdict.voice is not None
    if voice and refused.error == "unavailable" and refused.cause == TRANSCRIBER_UNAVAILABLE:  # nothing was sent
        return await _unavailable(item, former)
    if refused.error == "request_invalid":  # nothing was sent now, and this text never will be
        return await _final_handed(item, _refused_text(item, refused), _refusal_reason(refused))
    return await _hold_handed(item, unknown=True, reason=_refusal_reason(refused))


def _refused_text(item: _Item, refused: GuestRefused) -> str:
    """The fixed text of the guest's `request_invalid` (nothing was sent): a file the tool would not attach (ADR-908),
    a voice message without a transcript by its cause (`REFUSED_VOICE`), else "not delivered"."""
    if item.verdict.file is not None:
        return texts.ATTACHMENT_REFUSED
    return REFUSED_VOICE.get(refused.cause or "", texts.NOT_DELIVERED)


async def _unavailable(item: _Item, former: _VoiceWait | None) -> bool:
    """The guest's `TRANSCRIBER_UNAVAILABLE` for a voice message: held and handed over again after `VOICE_HOLD_S`
    (`_hold_voice`), its count in a row continued from `former` (the wait before this hand-over); the
    `MAX_UNAVAILABLE_HOLDS`-th in a row settles it with "not delivered" ("may not have arrived" after an unknown
    outcome), as the owner's later texts wait behind it."""
    failed = 1 + (former.unavailable if former is not None else 0)
    reason = f"guest_unavailable_{TRANSCRIBER_UNAVAILABLE}"
    if failed >= MAX_UNAVAILABLE_HOLDS:
        return await _voice_text(item, texts.NOT_DELIVERED, reason=reason)
    return await _hold_voice(item, reason=reason, spaced=True, unavailable=failed)


def _held(item: _Item, reason: str) -> None:
    """The log line of one hold of a prompt, a voice message or a file: why it waits and how many passes it had
    (production 2026-12-11: texts were held for minutes and ended "not delivered" without one line on any device). A
    kept one logs its `kept` line, once per reason (`_kept_line`)."""
    if item.kept is not None:
        _kept_line(item, reason)
        return
    log_line(
        item.context,
        f"held owner={item.owner} update_id={item.update_id} session_id={item.poll.session_id}"
        f" attempt={item.attempts + 1} reason={reason}",
    )


def _outcome(text: str) -> str:
    """The word of a settle's log line for its fixed text (never the text itself)."""
    if text == texts.NOT_DELIVERED:
        return "not_delivered"
    if text in (texts.NOT_FETCHED, texts.ATTACHMENT_NOT_FETCHED):
        return "not_fetched"
    return OUTCOMES.get(text, "answered")


def _settled_line(item: _Item, outcome: str, reason: str) -> None:
    """The log line of a prompt, a voice message or a file settled with a fixed text after it waited, was refused or
    could not be handed over (the other files of an album answered once: without a text); written once the update is
    settled - its text sent, or given up after a failure `send_fixed` logged (`fixed_text_failed`) - never while the
    bot's pause keeps it."""
    log_line(
        item.context,
        f"{outcome} owner={item.owner} update_id={item.update_id} session_id={item.poll.session_id}"
        f" attempts={item.attempts + 1} reason={reason}",
    )


async def _hold(item: _Item, *, reason: str, unknown: bool = False) -> bool:
    """Hold the update for a later pass without a word; after `MAX_HOLDS` passes, and at once when it is kept already,
    it is kept with a word to its chat until it can be handed over or its age ends it (`_park`). It is handed over again
    with the same event ID, also after an unknown outcome (`unknown` now, or `item.unknown` on its row, also for an
    update found `delivering`): the hub refuses a repeat (`prompt_taken`), so nothing arrives twice. Every hold of a
    prompt ends here (the orchestrator starting, `orchestrator_starting`, a resume, an older guest, `state_conflict`,
    `not_found`, an unknown outcome), so each follows this rule - but for a voice message the guest still transcribes
    (`voice_in_progress`) or held while it transcribes another (`transcriber_busy`), which first has its own budget in
    time and in passes (`_voice_busy`). Every hold is logged with `reason` (`_held`, `_kept_line`)."""
    unknown = unknown or item.unknown
    if item.kept is not None or item.attempts + 1 >= MAX_HOLDS:
        return await _park(item, texts.KEPT, reason, unknown=unknown)
    _held(item, reason)
    return await _keep(item, unknown=unknown)


async def _keep(item: _Item, *, unknown: bool = False, owed: str | None = None) -> bool:
    """Keep the update `held` for a later pass: one more attempt (none when the pass was counted before its work,
    `_Item.counted`), and `unknown` and `owed` once set stay set (`store.mark`); False (the poller offers it again)."""
    async with session(item.context.pool) as conn:
        await store.mark(
            conn, item.owner, item.update_id, store.HELD, unknown=unknown, owed=owed, count=not item.counted
        )
    return False


async def _count_pass(item: _Item) -> _Item:
    """Count this pass in the update's stored `attempts` before a voice message's download and hand-over start
    (`store.count_pass`): a daemon that stops or crashes during them - a crash loop - still counts each pass. Such a
    loop never reaches a hold, so `MAX_HOLDS` never ends it; it is bounded only by `MAX_VOICE_HOLDS`, which
    `_voice_prompt` checks before the download (81 passes, 80 hand-overs). The hold after a pass that ends counts
    nothing more."""
    async with session(item.context.pool) as conn:
        await store.count_pass(conn, item.owner, item.update_id)
    return replace(item, counted=True)


async def _once_per_album(item: _Item, text: str) -> bool:
    """A fixed text that goes once per album (`media_group_id`: Telegram sends each picture or video of an album as an
    update of its own): `FILES_NOT_YET` for a file, `TEXT_ONLY` for a video. The other messages of an album answered
    with that text already are settled without one (an album of photos and videos gets each text once). The albums
    answered are kept in this daemon's memory (`ALBUMS`, at most `ALBUMS_MAX`, the oldest dropped first); a text kept
    for the bot's pause does not count its album as answered."""
    album = item.verdict.album
    if album is None:
        return await _answer(item, text)
    albums = _albums(item.context)
    key = (item.owner, item.verdict.chat_id, album, text)
    if key in albums:
        return await _settle(item.context, item.owner, item.update_id, store.ANSWERED)
    settled = await _answer(item, text)
    if settled and _current(item):  # an owner forgotten meanwhile (`forget`) keeps no album
        albums[key] = None
        while len(albums) > ALBUMS_MAX:
            del albums[next(iter(albums))]
    return settled


def forget(context: Any, owner: str) -> None:
    """Drop what this daemon keeps in memory for the owner: the voice waits (also an owed text) and the albums answered
    - when the owner's bridge stops (`bridge.Bridge.stop`) or the owner retires here (the hub names another session,
    `bridge._retire`): the owner's updates are not polled any more. The owner's epoch moves on (`_epochs`), so a
    hand-over that still runs keeps nothing afterwards (`_current`) and cannot undo this."""
    epochs = _epochs(context)
    epochs[owner] = epochs.get(owner, 0) + 1
    _gathers(context).pop(owner, None)
    _orders(context).pop(owner, None)
    _reasons(context).pop(owner, None)
    waits, albums = _voice_waits(context), _albums(context)
    for key in [key for key in waits if key[0] == owner]:
        del waits[key]
    for album in [album for album in albums if album[0] == owner]:
        del albums[album]
    receipts.forget(context, owner)
    agentinbox.forget(context, owner)


def _albums(context: Any) -> dict[tuple[str, int, str, str], None]:
    """The albums answered already with each text, oldest first (`_once_per_album`, `ALBUMS`)."""
    found = getattr(context, ALBUMS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, ALBUMS, found)
    return cast(dict[tuple[str, int, str, str], None], found)


async def _act(item: _Item, bot: Bot) -> bool:
    """Act on the verdict of an update that was not handed over before."""
    action = item.verdict.action
    if action == REFUSE:
        return await _settle(item.context, item.owner, item.update_id, store.REFUSED, refused=1)
    if action == TEXT_ONLY:
        return await _once_per_album(item, texts.TEXT_ONLY)
    if action == IGNORE:  # a service message: nobody wrote it, so no answer and not counted `refused`
        return await _settle(item.context, item.owner, item.update_id, store.ANSWERED)
    if action in (HELP, STATUS, QUESTION_CLOSED):
        return await _answer(item, await _own_text(item))
    if item.verdict.download is None:  # a file of a form Telegram does not send has nothing to download
        return await (_no_file(item) if action == FILES else _prompt(item))
    # a voice message, or a picture or a file (ADR-908) handed over as one
    return await _voice_prompt(item, _early(item.verdict))


async def _own_text(item: _Item) -> str:
    """The fixed text of a verdict the bridge answers itself: `/help`, `/status` or a closed question."""
    if item.verdict.action == STATUS:
        return await _status(item)
    return texts.HELP if item.verdict.action == HELP else texts.QUESTION_CLOSED


async def _no_file(item: _Item) -> bool:
    """A file of a form Telegram does not send names nothing to download: "could not be fetched" once per album, its
    settle logged `not_fetched` with the reason `no_file`."""
    settled = await _once_per_album(item, texts.ATTACHMENT_NOT_FETCHED)
    if settled:
        _settled_line(item, "not_fetched", "no_file")
    return settled


def _early(verdict: Verdict) -> str | None:
    """The fixed text of a voice message or a file by what Telegram names, before any download (None: download it)."""
    if verdict.voice is not None:
        return media.too_long_or_large(verdict.voice)
    return media.file_too_large(cast(media.File, verdict.file))


def _for_orchestrator(verdict: Verdict) -> bool:
    """Whether the update waits for the orchestrator: a text, or a voice message or a file that may be downloaded - not
    one the bridge answers by what Telegram names (`_early`, `_no_file`)."""
    if verdict.action not in HANDED:
        return False
    if verdict.download is None:
        return verdict.action != FILES
    return _early(verdict) is None


async def _status(item: _Item) -> str:
    """The text of `/status`: the state of the orchestrator's session as this device holds it - not
    running (ended or unknown here), not connected (its orchestrator revoked), working on a turn, waiting for a message,
    paused (a message wakes it when `_prompt` can resume it; not during a credit or model pause or its backoff) or
    starting. As a text to it would be answered: a session waiting in its terminal without a prompt on its way is
    `texts.FIRST_MESSAGE` (`_first_prompt`), and a paused or running session without a `runner.orchestrator` row, or
    with a `registered` one, whose orchestrator the hub's word says waiting cannot connect (`_hub_word`, the only hub
    request of `/status`) gets that text (`texts.NOT_CONNECTED`, `texts.NOT_APPROVED`), and a paused one whose
    organization has no credit left `texts.NO_CREDIT`."""
    async with session(item.context.pool) as conn:
        current = await records.get(conn, item.poll.session_id)
        pairing = await orchestrator_store.get(conn, item.poll.session_id)
    if current is None or current.state in ENDED:
        return texts.NOT_RUNNING
    if pairing is not None and pairing.state not in orchestrator_store.RELAYING:
        return texts.NOT_CONNECTED
    unconnected = await _status_unconnected(item, current, pairing)
    if unconnected is not None:
        return unconnected
    if current.state in RESUMABLE:
        deliverer = deliverer_for(item.context)
        credit = deliverer is not None and pause.no_credit(deliverer.env, current)
        return texts.NO_CREDIT if credit else texts.STATUS_PAUSED
    if pairing is None or current.state not in RUNNING | WORKING:
        return texts.STATUS_STARTING
    return texts.STATUS_WORKING if current.state in WORKING else texts.STATUS_WAITING


async def _status_unconnected(
    item: _Item, current: records.LocalSession, pairing: orchestrator_store.Pairing | None
) -> str | None:
    """The text `/status` shares with a text to the session (`_status`): `texts.FIRST_MESSAGE` for a session waiting in
    its terminal without a prompt on its way (`_prompt_open`), the text of the hub's word for a paused or running one
    whose orchestrator is not handed over here (`_hub_word`); else None."""
    if current.state == TERMINAL and pairing is None:
        return None if await _prompt_open(item, current) else texts.FIRST_MESSAGE
    if (pairing is None or pairing.state == REGISTERED) and current.state in RESUMABLE | RUNNING:
        text, _reason, _row = await _hub_word(item, pairing)
        return text
    return None


async def _voice_prompt(item: _Item, early: str | None) -> bool:
    """Hand a voice message over (`_prompt`): one too long or too large gets its fixed text at once, and one whose
    fixed text was kept for the bot's pause only that text (`_VoiceWait.owed`), without a new download or hand-over.
    Without a wait in memory - after a restart, which forgets the waits and an owed text - an update whose stored
    passes reached `MAX_VOICE_HOLDS` is settled with "not delivered" ("may not have arrived" after an unknown outcome)
    without a download: the stored passes bound the repeats across restarts, also of a daemon that crashes in each
    pass during the download or the hand-over (`_count_pass` counts the pass before them). `early` is the fixed text by
    what Telegram names (`media.too_long_or_large`, `media.file_too_large`), None when it may be downloaded; a picture
    or a file (ADR-908) takes this path as well."""
    if early is not None:
        return await _final(item, early, "too_long_or_large")
    waiting = _voice_waits(item.context).get(_voice_key(item))
    if waiting is not None and waiting.owed is not None:
        return await _voice_text(item, waiting.owed, unknown=waiting.unknown, reason=waiting.reason)
    if waiting is None and item.attempts + 1 >= MAX_VOICE_HOLDS:
        return await _voice_text(item, texts.NOT_DELIVERED, reason="max_voice_holds")
    return await _prompt(item)


async def handle(
    context: Any,
    poll: Poll,
    bot: Bot,
    client: TelegramClient,
    update: Mapping[str, Any],
    *,
    members: Sequence[Mapping[str, Any]] = (),
    behind: Behind | None = None,
) -> str:
    """Handle one update (module docstring): `SETTLED`, `LINKED` or `WAIT`; with `members` (`group`, ADR-911) the
    update is the lead of a group, and its members are settled with it. With `behind` the update waits behind a kept
    one (`_park`): what the orchestrator would get is kept as well (`_keep_behind`), never handed over before it, and
    everything the bridge answers itself is settled as always. The voice waits of the owner's former bots
    are dropped first (their updates are not polled any more), and once the update settled - whatever its verdict now,
    also an account unlinked during the bot's pause - its own wait, owed text or not, has no use any more."""
    owner, update_id = poll.owner_id, int(update["update_id"])
    if behind is None:
        _reasons(context).pop(owner, None)  # judged anew now
    waits = _voice_waits(context)
    for key in [key for key in waits if key[0] == owner and key[1] != poll.bot_id]:
        del waits[key]
    outcome = await _handle(context, poll, bot, client, update, members=members, behind=behind)
    if outcome != WAIT:
        waits.pop((owner, poll.bot_id, update_id), None)
        ended = f"kept_ended owner={owner} update_id={update_id}"
        _kept_lines(context).end((owner, poll.bot_id, update_id), ended)
        for member in members:  # kept behind another message before it joined this group (`_keep_behind`)
            member_id = int(member["update_id"])
            ended = f"kept_ended owner={owner} update_id={member_id}"
            _kept_lines(context).end((owner, poll.bot_id, member_id), ended)
        if members:
            await _settle_members(context, owner, update_id, members)
        if questions.is_answer(update):  # an answered question's poll or buttons close at once (ADR-993)
            await questions.close_owed(context, owner, client)
    return outcome


_ANSWER_ACTIONS = {
    questions.ANSWER: PROMPT,
    questions.REFUSE: REFUSE,
    questions.IGNORE: IGNORE,
    questions.CLOSED: QUESTION_CLOSED,
}
"""The verdict of each kind of vote or press (`questions.Answer.action`)."""


async def _answered(context: Any, poll: Poll, bot: Bot, update: Mapping[str, Any]) -> questions.Answer | None:
    """What a vote or a press is (`questions.answer_of`, ADR-993); None for any other update."""
    if not questions.is_answer(update):
        return None
    sync = runtime(context)
    # without the storage key no question opens: every vote or press of a linked account is answered as closed
    storage_key = b"" if sync is None else sync.storage_key
    return await questions.answer_of(context, poll.owner_id, bot, storage_key, update)


_INBOX_KINDS = {PROMPT: agentinbox.TEXT, VOICE: agentinbox.VOICE, FILES: agentinbox.FILE}
"""The kind of the inbox entry of each handed-over verdict (`agentinbox.entry`, ADR-5556)."""


def _verdict(answer: questions.Answer) -> Verdict:
    """The verdict of a vote or a press: an answer is a prompt with its text (it has no message to mark)."""
    return Verdict(_ANSWER_ACTIONS[answer.action], answer.user_id, answer.chat_id, answer.text)


async def _handle(
    context: Any,
    poll: Poll,
    bot: Bot,
    client: TelegramClient,
    update: Mapping[str, Any],
    *,
    members: Sequence[Mapping[str, Any]],
    behind: Behind | None,
) -> str:
    """`handle` without the voice waits and the members' settling."""
    owner, update_id = poll.owner_id, int(update["update_id"])
    epoch = _epochs(context).get(owner, 0)  # before any wait: a `forget` during the handling moves it on
    async with session(context.pool) as conn:
        found = await store.update(conn, owner, update_id)
    if found is not None and found.state in store.SETTLED:
        return SETTLED  # a duplicate delivery of an update handled before
    attempts = 0 if found is None else found.attempts
    # an update found `delivering` was handed over when the daemon stopped: its outcome is unknown
    unknown = found is not None and (found.unknown or found.state == store.DELIVERING)
    owed = found.owed if found is not None else None
    answer = await _answered(context, poll, bot, update)
    verdict = classify(update, bot, members) if answer is None else _verdict(answer)
    if answer is not None and found is None:  # a press is answered once, at its first handling
        await questions.acknowledge(context, owner, client, answer)
    if owed is not None and verdict.action != START:
        # a `/start` kept with the text it is owed takes that path whatever it reads as now (a new username of the bot
        # makes it no `/start` of this bot any more, `linking.start_argument`): the owed text goes to its sender
        verdict = _as_start(update)
    # the event ID of an update handed over before is the stored one, also after a new token of the same bot; it is
    # derived only for a prompt (no other update is handed over, and its HMAC is no work for a stranger's update)
    event_id = found.event_id if found is not None and found.event_id is not None else None
    if event_id is None:
        # a text, a voice message, a file or an answer to a question (with the date of the question's message)
        date = None if answer is None else answer.date
        event_id = prompt_id(bot, update, date) if verdict.action in HANDED else ""
    ids = tuple(int(member["update_id"]) for member in members)
    item = _Item(context, poll, client, update_id, attempts, verdict, event_id, unknown, owed, epoch, members=ids)
    item = replace(item, date=_date_of(update))
    if found is not None:
        item = replace(item, kept=found.kept, told=found.told)
    if item.unknown and item.verdict.action not in HANDED:
        # it may have arrived (handed over before the daemon stopped, or a hand-over with an unknown outcome while it
        # was kept), and its account is no longer linked: `uncertain`, not counted `refused`, and no text to a chat
        # that is no longer linked
        await _settle(context, owner, update_id, store.UNCERTAIN)
        return SETTLED
    if item.verdict.action == START:
        return await _start(item, bot)
    if item.verdict.action in HANDED and event_id:
        # the same message for the owner's local agents with full access (ADR-5556): an entry with its kind for every
        # handed-over update, once per event ID; it raises nothing and decides nothing about the hand-over below
        body = agentinbox.entry(
            _INBOX_KINDS[item.verdict.action],
            None if item.verdict.action == VOICE else item.verdict.text,
            item.verdict.chat_id,
            item.verdict.user_id,
            item.date,
        )
        await agentinbox.offer(context, owner, poll.session_id, event_id, body)
    if behind is not None and _for_orchestrator(item.verdict):
        return SETTLED if await _keep_behind(item, behind) else WAIT
    # also an update found `delivering` (the daemon stopped after the hand-over): handed over again with the same
    # event ID (module docstring)
    return SETTLED if await _act(item, bot) else WAIT
