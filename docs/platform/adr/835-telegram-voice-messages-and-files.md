# ADR-835: Telegram step 2 – voice messages (transcribed) and files from linked accounts reach the hosted orchestrator as prompts with sealed attachments; replies stay text

Status: Proposed (2026-12-09; nothing of step 2 is built until the owner takes the decisions D-835-1 to D-835-3 of §7.
Step 1, ADR-706, is unchanged and works without this ADR)

- [KONZEPT](../KONZEPT.md): [E-69](../KONZEPT.md#e-69), [E-57](../KONZEPT.md#e-57), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [§5 Punkt 2](../KONZEPT.md#k-5-b2)
- Deviates from DESIGN.md: none beyond ADR-001; keeps the open deviation from E-62 / ADR-538 of ADR-706 and widens it by the file and audio bytes the runner downloads (§6)
- Summary: a voice message of a linked Telegram account is transcribed and its transcript becomes the prompt text, a document or photo becomes a sealed attachment of the prompt (the existing attachment path of ADR-109), the voice's audio is attached as well; the answers stay text; the repository has no speech-to-text service, and the sealed upload needs two attachment writes the hosted orchestrator's agent does not have, so the service (D-835-1), the upload path (D-835-2) and the limits (D-835-3) wait for the owner

## Context

The owner's concept (E-69, quoted in KONZEPT): „Schritt 2 ergänzt Sprachnachrichten (transkribiert) und Dateiuploads",
„Nach Umsetzung von Schritt 2 können Sprachnachrichten und Dateien verarbeitet werden; sämtliche Antworten bleiben Text",
and „Die Telegram-Integration darf ihm keine zusätzlichen Arbeitsberechtigungen geben."

What exists after step 1 ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)):

- The runner of the device that serves the user's hosted orchestrator polls the user's bot, takes the text of a linked
  account's private chat and hands it to the guest (`POST /v1/sessions/{id}/orchestrator/telegram`); the guest runs
  `agent-platform telegram-prompt --session` as `agent-orch`, which signs it as a `prompt` of the orchestrator's task with
  `channel: "telegram"`. Every other message of a linked account (voice, audio, photo, document, video, sticker, ...) gets
  the fixed text-only answer (`agent_runner.telegram.texts`, ADR-706 §1).
- Prompt attachments ([ADR-109](109-prompt-attachments.md), `04-crypto.md` §4.14): the author seals each file
  under `WK` of the task's workgroup (`agent_runner.crypto.attachment`, at most `MAX_BYTES` = 32 MiB per file in
  chunks of 1 MiB, at most `MAX_ATTACHMENTS` = 10 per prompt), uploads the chunks (`PUT
  /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`) and commits them (`POST …/commit`), both `task:write`;
  the prompt body names each file by a reference under the author's signature. The executing device downloads, checks
  and opens them and puts them into the session's workspace (`agent_runner.prompts.attachments`). The organisation's
  sealed attachment bytes are bounded by `AGENT_HUB_ATTACHMENT_ORG_BYTES` (50 GiB by default). The web shows them.
- The hosted orchestrator's agent may write only `ORCHESTRATION_WRITES` (`agent_hub.agents.scope`, the runner's copy
  `agent_runner.orchestrator.scope`; ADR-320 §3). The two attachment writes are **not** among them: today the
  orchestrator's agent cannot attach a file to any prompt.
- **No speech-to-text exists in the repository** (no library, no service, no configuration; the only "transcript" is
  the session transcript of the agent program). The platform's model access (`OPENROUTER_KEY_FILE`, ADR-081) is a paid
  external provider.
- Telegram's Bot API (cloud) lets a bot download files of at most 20 MB (`getFile`, then
  `https://api.telegram.org/file/bot<token>/<file_path>`; the path is valid for at least one hour). A voice message is
  OGG/Opus with `duration` and `file_size`; a photo comes in several sizes; a document carries `file_name`, `mime_type`
  and `file_size`; each item of an album is a message of its own with a `media_group_id`; a caption has at most 1024
  characters.

## Decision (proposed)

### 1. What reaches the orchestrator
- A message of a linked account in its private chat (the same sender rule as ADR-706 §4: a person, not forwarded, not
  an edit) with a `voice`, an `audio`, a `document` or a `photo` becomes one prompt of the orchestrator's task with
  `channel: "telegram"`, signed by the user's agent exactly as a text (ADR-706 §4: `running_only`, the same event ID
  rule, the same holds, `MAX_HOLDS` and fixed texts):
  - **voice / audio**: the prompt text is the transcript (§3), prefixed by one fixed line that it is the transcript of
    a voice message (so the orchestrator and the web reader know it is no typed text); the audio file is attached
    (§2; the platform's rules allow it: an attachment is a sealed file of the prompt like any other).
  - **document / photo**: the file is attached (for a photo the largest size within the limit, §5); the prompt text
    is the caption, or one fixed line „file sent over Telegram" when there is none (a prompt text is never blank,
    `tasks.checked_prompt`).
- One message is one prompt. An album arrives as several messages and becomes several prompts, in order; the runner
  does not buffer or join them (no new state, no new window).
- Video, video note, sticker, animation, location, contact, poll and every other kind keep the fixed answer of step 1,
  whose wording changes to "only text, voice messages, files and photos reach your orchestrator" (English and German).
- Replies stay text: the mirror (ADR-706 §5) is unchanged and never sends a file.

### 2. The sealed upload (needs D-835-2)
The file must be sealed by the prompt's author, the user's agent in the orchestrator's VM, under `WK` of the task's
workgroup – the runner must not seal it (it would author content under the workgroup key, against `E3_prompt_by_device`
in spirit and against ADR-538 §4a / P7). The recommended path (option F1 of D-835-2):

- The runner downloads the file from Telegram (§4) and hands it to the guest with the update; the guest stages it in a
  directory only `agent-orch` reads and runs `telegram-prompt --session` with the staged files named on stdin; the tool
  seals and uploads them (`agent_platform.attachments.seal`/`send`, unchanged) and sends the prompt naming them
  (`tasks.send_prompt(..., files=...)`, unchanged); the guest removes the staged files afterwards.
- For that the hub and the runner relay admit `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` and `POST
  /v1/workgroups/{wg}/attachments/{object}/commit` for the hosted orchestrator's agent **only in the workgroup of its
  own task** (where the orchestrator's prompts live). This is an added hub write of the orchestrator's agent: an upload
  of a sealed object into its own workgroup, counted against the organisation's attachment bytes. It gives the
  orchestrator no capability to act: it names no other task, starts nothing, and a committed object that no prompt
  names is inert storage.
- So the model gains nothing from it: `--file` of `task prompt` is refused in session mode (`relay.PATH_OPTIONS`
  gains `--file`), so the orchestrator's model cannot attach files of the VM to prompts of other tasks through the MCP
  server; only the guest's own command uploads.

### 3. Transcription (needs D-835-1)
Recommended (option T1 of D-835-1): an open-source speech-to-text engine with a multilingual model in the golden image
of the session VM, run by the guest (not by the model, not on the runner), offline, before it runs
`telegram-prompt`. The audio never leaves the platform, nobody is paid per use, and the runner gets no new content to
process. Its cost is the image size (the model file), the session VM's CPU time while it transcribes and the latency;
the engine and model size are chosen by a measurement on the golden (German and English voice messages) before the
build, not here.

A transcript that fails (the engine refuses the audio, or it is empty) settles the update with a new fixed text "the
voice message could not be transcribed – please write it as text"; the audio is not sent alone.

### 4. Download from Telegram (runner)
- The Telegram client gains `getFile` and the download of the file path, with the same rules as every call (no URL in a
  log line or an exception, closed error kinds, the bot's shared `429` pause). The download is read with a hard cap of
  the limit of §5 plus one byte; a larger answer is refused without keeping the bytes.
- The file is downloaded only for an update that would be handed over (the session runs, the guest has the change
  `ADR-835`), held in memory only for that hand-over (one update at a time, as the poller handles them) and never written
  to the runner's disk or log. A repeat (an unknown outcome, ADR-706 §4) downloads it again; the event ID rule is
  unchanged, so the prompt arrives at most once. A repeat after an unknown outcome may leave the objects of the first
  attempt committed but named by no prompt (counted in the organisation's attachment bytes, never shown).
- A file over the limit (by `file_size` before the download, or by the cap) settles the update with a new fixed text
  that the file is too large (with the limit); Telegram's own refusal of a file over 20 MB is the same text.

### 5. Limits (needs D-835-3)
Reused, no new number: a file at most 20 MB, the smaller of Telegram's own download limit and `attachment.MAX_BYTES`
(32 MiB); one prompt per message, so at most one file per prompt (for a voice message its audio) – far below
`MAX_ATTACHMENTS`; the transcript at most `tasks.PROMPT_MAX` (65,536 characters), a longer one cut with a fixed note;
the organisation's `AGENT_HUB_ATTACHMENT_ORG_BYTES`. New, named as a deviation for the owner: a voice message at most
**10 minutes** (`duration`), because 20 MB of Opus are many hours of speech and the transcription costs the session
VM's CPU; a longer one gets the "too long" fixed text.

### 6. Security and the open deviations
- Authorization, token protection and data separation are those of ADR-706: only a linked account's private chat, the
  token opened only on the serving device, never in a session, VM, log or the hub. The hub sees sealed chunks, their
  sizes and digest only (zero knowledge kept); the file name, type and transcript travel inside the sealed prompt.
- E-62 / ADR-538 (ADR-706's open deviation, its decision D1 "where the token is opened" stays the owner's open
  decision): step 2 widens it - the runner device downloads file and audio bytes with the token and carries them to
  the guest, as it carries the texts. Its end is the same (the central executor, at the latest P6; the content under
  ADR-538 §4a / P7).
- E-57 stays open as in ADR-706: Telegram sees the voice messages and files the user sends (the notice of ADR-706 §5
  says so; its wording gains "voice messages and files").
- E-66: nothing is deleted at the hub; the runner's rows still hold IDs and states only (no new runner table is
  needed); the staged files in the guest are removed after the hand-over, being transient copies of sealed content.

### 7. Decisions for the owner
- **D-835-1 – the transcription service.**
  - T1 (recommended): an open-source engine with its model in the session VM's golden, run by the guest offline. No
    third party, no per-use cost, no new content on the runner; image size, VM CPU, latency.
  - T2: the same engine on the runner device. Widens the E-62 deviation further (the runner processes content); not
    recommended.
  - T3: an audio-capable model through the platform's existing model access (OpenRouter). Paid per use; the audio goes
    to a third party.
  - T4: a dedicated paid speech-to-text provider. A new vendor, a new credential and contract; the audio goes to a
    third party.
  - T5: no transcription: voice messages keep the fixed answer, step 2 ships files only.
- **D-835-2 – the added attachment write of the orchestrator's agent.**
  - F1 (recommended): the two attachment writes for the orchestrator's agent, only in its own task's workgroup, and
    `--file` refused in session mode (§2). Amends ADR-320 §3 and ADR-706 §8 (`ORCHESTRATION_WRITES`).
  - F2: the runner seals and uploads through a new device route. No right of the orchestrator changes, but the device
    authors sealed content under `WK` (against ADR-538 §4a / P7) and a new hub write route is needed.
  - F3: no hub attachment: the runner imports the file into the orchestrator's workspace (the guest's file import, as
    prompt delivery does) and the prompt text names its path. No new right or route, but the file is not part of the
    conversation (the web shows only the line), and it is not the sealed path the concept asks for.
- **D-835-3 – the limits** of §5, in particular the new 10-minute bound of a voice message.

## Consequences (once decided as recommended)
- Hub: `ORCHESTRATION_WRITES` gains the two attachment writes with the own-workgroup check; no migration.
- Runner: the client's `getFile` and download, the classification of §1, the hand-over with files; the copy of
  `ORCHESTRATION_WRITES`; no migration (the update rows keep their states).
- Guest: the staged files, the transcription and the route change, as the guest change `ADR-835`
  (`src/agent_guest/contract_changes`); the runner hands a voice message or file only to a guest with it and keeps the
  step-1 fixed answer for an older golden.
- Agent tool: `telegram-prompt` takes staged files; `--file` refused in session mode.
- Web: the "via Telegram" mark is unchanged; the attachments show as for every prompt; the notice text and §8.4 of
  `06-web.md` name voice messages and files.
- Tests: complete line and branch coverage with real PostgreSQL; Telegram (`getFile`, the download) and the
  transcription engine are replaced by fakes in every test.

## Alternatives considered
See the options of §7. Joining an album into one prompt was rejected: it needs a buffer and a window on the runner
for no gain in the conversation.

## Deviation from DESIGN.md
None beyond ADR-001. The deviation from E-62 / ADR-538 is ADR-706's, widened as §6 says.
