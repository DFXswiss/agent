# ADR-835: Telegram step 2 – voice messages of linked accounts are transcribed offline in the orchestrator's VM and reach the hosted orchestrator as prompts; files wait for the attachment decision; replies stay text

Status: Accepted in part (2026-12-09): the voice path (§1, §3–§5) with the coordinator's decisions D-835-1 (T1) and
D-835-3 is built.
The sealed attachments (§2: the audio of a voice message, documents, photos) are open until the owner
decides D-835-2; until then files get a fixed text.
This ADR amends ADR-706 §1 and §6; step 1 works without it.
Amended by [ADR-911](911-telegram-forwarded-messages.md) (2026-12-10): a forwarded message - also a forwarded voice
message or file - is no longer answered with the text-only reply; its text or caption reaches the orchestrator in a
marked block, and what is not passed on is named there (§1).
Amended by [ADR-908](908-telegram-pictures-and-files-as-attachments.md) (2026-12-10): the owner's directive decides
D-835-2 for F1 - pictures and files become prompts with the file attached, and the orchestrator passes them on with
`--attach`; `--file` stays refused in session mode, and the writes are not limited to the orchestrator's own workgroup
(ADR-908 §4).
A guest without the change `ADR-908` keeps the fixed text of §1.

- [KONZEPT](../KONZEPT.md): [E-69](../KONZEPT.md#e-69), [E-57](../KONZEPT.md#e-57), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [§5 Punkt 2](../KONZEPT.md#k-5-b2)
- Deviates from DESIGN.md: none beyond ADR-001; keeps the open deviation from E-62 / ADR-538 of ADR-706 and widens it by the audio bytes the runner downloads (§6)
- Summary: a voice message of a linked Telegram account is downloaded by the serving runner (at most 20 MiB, at most 10 minutes), transcribed offline by the guest of the orchestrator's VM (whisper.cpp with the multilingual model `small`, in a sandboxed unit) and its transcript, after a fixed first line, becomes the prompt's text through the step-1 path;
  documents, photos and audio files get a fixed text that files are not accepted yet, because the sealed upload needs two attachment writes the hosted orchestrator's agent does not have (D-835-2, the owner's); answers stay text

## Context

The owner's concept (E-69, quoted in [KONZEPT](../KONZEPT.md#e-69)): „Schritt 2 ergänzt Sprachnachrichten (transkribiert) und Dateiuploads",
„Nach Umsetzung von Schritt 2 können Sprachnachrichten und Dateien verarbeitet werden; sämtliche Antworten bleiben Text",
and „Die Telegram-Integration darf ihm keine zusätzlichen Arbeitsberechtigungen geben."

What exists after step 1 ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)):

- The runner of the device that serves the user's hosted orchestrator polls the user's bot, takes the text of a linked
  account's private chat and hands it to the guest (`POST /v1/sessions/{id}/orchestrator/telegram`); the guest runs
  `agent-platform telegram-prompt --session` as `agent-orch`, which signs it as a `prompt` of the orchestrator's task with
  `channel: "telegram"`.
  Every other message of a linked account got the fixed text-only answer (ADR-706 §1).
- Prompt attachments ([ADR-109](109-prompt-attachments.md), `04-crypto.md` §4.14): the author seals each file
  under `WK` of the task's workgroup (`agent_runner.crypto.attachment`, at most `MAX_BYTES` = 32 MiB per file in
  chunks of 1 MiB, at most `MAX_ATTACHMENTS` = 10 per prompt), uploads the chunks (`PUT
  /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`) and commits them (`POST …/commit`), both `task:write`;
  the prompt body names each file by a reference under the author's signature.
- The hosted orchestrator's agent may write only `ORCHESTRATION_WRITES` (`agent_hub.agents.scope`, the runner's copy
  `agent_runner.orchestrator.scope`; ADR-320 §3).
  The two attachment writes are **not** among them: today the
  orchestrator's agent cannot attach a file to any prompt.
- No speech-to-text existed in the repository (the only "transcript" is the session transcript of the agent program).
  The platform's model access (`OPENROUTER_KEY_FILE`, ADR-081) is a paid external provider.
- Telegram's Bot API (cloud) lets a bot download files of at most 20 MB (Telegram's name of the bound, taken as 20 MiB here) (`getFile`, then
  `https://api.telegram.org/file/bot<token>/<file_path>`).
  A voice message is OGG/Opus with `duration` and usually
  `file_size`; each item of an album is a message of its own.

## Decisions taken

- **D-835-1 – the transcription service: T1** (coordinator, 2026-12-09).
  An offline open-source engine whose model
  ships in the session VM image, run by the guest.
  Reason: no third party sees the audio, there is no per-use cost, and
  it fits E-62's direction better than the runner (the runner carries the audio, it does not process it).
- **D-835-3 – the limits** (coordinator, 2026-12-09): 20 MB per file (Telegram's download limit, taken as 20 MiB, §5), the existing
  65,536-character prompt limit for transcripts, and 10 minutes per voice message - a new bound with its own job (§5),
  listed in `tests/platform/fixed_limits.json`.
- **D-835-2 – the attachment write right: open, the owner's.** No right is added until the answer comes (§2).

## Decision

### 1. What reaches the orchestrator (built)
- A message of a linked account in its private chat (the sender rule of ADR-706 §4: a person, not forwarded, not an
  edit) with a `voice` (`file_id` and `duration`, `agent_runner.telegram.media.voice_of`) becomes one prompt of the
  orchestrator's task with `channel: "telegram"`, signed by the user's agent exactly as a text (ADR-706 §4:
  `running_only`, the same event ID rule, the same holds, `MAX_HOLDS` and fixed texts).
  Its text is the fixed first
  line `[Voice message over Telegram, transcribed automatically; the transcript may contain errors.]`, a blank line and
  the transcript (§3); its caption is not read.
- A `document`, a `photo` or an `audio` file (an audio file is a file: only a voice message is transcribed) gets the
  fixed text that files and pictures are not accepted yet and becomes no prompt (§2) - once per album: Telegram sends
  each item of an album as a message of its own with the same `media_group_id`, and the runner answers the album's
  first item and settles the others without a text (`inbound._once_per_album`; the albums answered live in the
  daemon's memory, at most 256, `inbound.ALBUMS_MAX`).
- A forwarded voice message is a forwarded message ([ADR-911](911-telegram-forwarded-messages.md)): it is not
  transcribed, and its block names it as not passed on.
  An edited voice message, a video, a sticker, an animation (a GIF, which Telegram sends with a `document`
  field as well; `media.has_file` tells it apart) and every other kind keep the text-only answer, whose wording now
  names text and voice messages - also once per album (an album of videos; an album of photos and videos gets each
  of the two texts once).
- One message is one prompt; an album is several messages.
  Replies stay text: the mirror (ADR-706 §5) is unchanged.

### 2. The sealed attachments (open: D-835-2)
Not built.
The audio of a voice message is not attached; documents and photos get the fixed text of §1.
The file must
be sealed by the prompt's author, the user's agent in the orchestrator's VM, under `WK` of the task's workgroup - the
runner must not seal it (it would author content under the workgroup key, against `E3_prompt_by_device` in spirit and
against ADR-538 §4a / P7).
The options before the owner:

- F1 (recommended): the runner downloads the file (§4) and hands it to the guest; the guest stages it where only
  `agent-orch` reads and runs `telegram-prompt --session` with the staged files; the tool seals and uploads them
  (`agent_platform.attachments`, unchanged).
  For that the hub and the runner relay admit the two attachment writes for
  the hosted orchestrator's agent **only in the workgroup of its own task**, and `--file` of `task prompt` is refused
  in session mode, so the orchestrator's model cannot attach files of the VM to prompts of other tasks.
  This is an
  added hub write of the orchestrator's agent (sealed storage in its own workgroup, counted against the organisation's
  attachment bytes) and amends ADR-320 §3 and ADR-706 §8.
- F2: the runner seals and uploads through a new device route.
  No right of the orchestrator changes, but the device
  authors sealed content under `WK` (against ADR-538 §4a / P7) and a new hub write route is needed.
- F3: no hub attachment: the runner imports the file into the orchestrator's workspace (the guest's file import, as
  prompt delivery does) and the prompt text names its path.
  No new right or route, but the file is not part of the
  conversation (the web shows only the line), and it is not the sealed path the concept asks for.

### 3. Transcription (built, D-835-1 T1)
- The engine is [whisper.cpp](https://github.com/ggml-org/whisper.cpp) 1.9.6 (MIT), built from its pinned source
  tarball in the golden build, with the multilingual Whisper model `small` (MIT, `ggml-small.bin` of one pinned
  revision): both pinned by SHA-256 in `images/versions.json` and installed to `/opt/agent-transcribe` by
  `images/provision/install.sh` (built with `GGML_NATIVE=OFF`, for the architecture and not for the build VM's CPU, so
  the golden runs on every device's CPU - on aarch64 gcc's default `armv8-a`; `install.sh` records the installed packages before and after it installs
  `build-essential` and `cmake` and purges exactly that difference by name after the build - the compiler, `make`,
  `cmake` and their dependencies, without `--autoremove` - and fails when one of them is left).
  `opusdec` decodes OGG/Opus to 16 kHz
  WAV of two channels (`--force-stereo`): it comes from Ubuntu's package `opus-tools` (BSD), which `install.sh` installs with `apt-get` (to `/usr/bin`,
  as the image's other Ubuntu packages; not pinned in `images/versions.json`, not in `/opt`).
- The guest (`agent_guest.transcribe`) runs `images/files/usr/local/lib/agent-transcribe/transcribe.sh` as a transient
  systemd unit: its own dynamic user (never root, never `agent-orch`, whose state directory holds the agent's keys), no
  network and no socket family at all (`RestrictAddressFamilies=` - over systemd-run's bus the empty allow list; the
  unit-file form `none` is refused by systemd-run 255), a private work directory in RAM of 64 MiB
  (`TemporaryFileSystem=/dev/shm:size=…,mode=1777` and `TMPDIR=/dev/shm`, `transcribe.TMP_DIR` and `TMP_SIZE_MAX`: the
  WAV, the audio and 4 MiB more; not `/tmp`, which `DynamicUser` keeps as a private directory on the disk, measured on
  systemd 255), no
  devices and no shared IPC (`PrivateIPC=yes`), an empty root of its own (`RootDirectory=/run/agent-transcribe/root`,
  `transcribe.ROOT_DIR`, root's and 0755, made by the guest before each unit, with `MountAPIVFS=yes`) in which it sees,
  read-only (`BindReadOnlyPaths`, `LinuxTranscriber.visible`), only `/usr/bin`, `/usr/lib`, `/bin` and `/lib` (and
  `/usr/lib64` and `/lib64` where they exist; `transcribe.SYSTEM_PATHS`: the shell, `python3` with its standard library,
  the decoder, the coreutils, `grep`, their libraries and the engine's, with the dynamic linker; a program of `/usr/bin`
  that is a link through `/etc/alternatives`, such as `awk`, does not run there, and the script uses none), the script,
  the engine's directory and the Ogg reader (the script and the reader bound as required: without the reader the unit
  does not start - `systemd-run` exits 226, systemd's `EXIT_NAMESPACE` - and the call fails, `transcriber_unavailable`,
  where a reader bound as optional let the script run and answer `untranscribable`, a final verdict on audio it never
  read; the engine's directory optional, as a missing engine is a child that cannot be run, the script's exit 69) - so
  a crafted audio that takes over the decoder or the engine reads no other
  file of the guest, also none that every account may read (`/etc`, `/opt/agent-guest`, `/var`, `/home`,
  `/usr/local`, `/usr/share`; systemd leaves the empty mount points of the bound paths in that directory, names without
  content); `TemporaryFileSystem=/` was tried first and is ignored by systemd 255 without a word (the unit saw the whole
  root), so the root is a directory; measured on systemd 255 (Ubuntu 24.04, aarch64, 2026-12-10) with the engine and
  model of `install.sh`: the real engine transcribes in that unit, and a Linux test shows from inside the real unit that
  `/etc/passwd`, `/var/lib/dpkg/status`, a file of `/usr/share` and a world-readable test file cannot be read (the unit
  of before read all of them) -, a read-only system in which the unit writes only what is its own and gone with it:
  the work directory in RAM and the fresh `/run` that `MountAPIVFS` mounts in its root (`transcribe.PRIVATE_RUN`: a
  file system in RAM of mode 1777 without a size of its own, private - the guest's `/run` is not in it and nothing
  written there reaches it -, every file bound by `LimitFSIZE`; the script writes nothing there), both counted to
  `MemoryMax`; the `/tmp` and `/var/tmp` of `PrivateTmp`, which `DynamicUser` forces, lie on the guest's disk without a
  total size (`LimitFSIZE` bounds each file only), so they are made inaccessible (`InaccessiblePaths=/tmp /var/tmp`;
  `ReadOnlyPaths` does not do it; measured on systemd 255: no private directory on the disk is mounted) and each is an
  empty, read-only, `noexec` `tmpfs` of the unit's own (`TemporaryFileSystem=/tmp:ro,noexec /var/tmp:ro,noexec`,
  `transcribe.EMPTY_TMP`; without it a mount point left in the root is a directory of the read-only root whose
  `noexec` follows the guest's `/run`, and `NoExecPaths` does nothing inside `RootDirectory` on systemd 255); a Linux
  test checks from inside the real unit that this `/run` is the unit's own, that `/tmp` and `/var/tmp` are such a
  `tmpfs` in a fresh root and where their mount points are left, and that writes to them, its root, `/etc`, `/var`
  and the bound system fail -, the system call set `@system-service` for the
  native architecture only (`SystemCallArchitectures=native`), no capabilities (an empty `CapabilityBoundingSet=`), no
  other process visible (`ProtectProc=invisible`), kernel tunables, modules and logs, the clock, the host name and the
  control groups protected, no namespaces (`RestrictNamespaces=yes`), no realtime scheduling, a locked personality,
  files for its own user only (`UMask=0077`), its own out-of-memory end without stopping anything else
  (`OOMPolicy=continue`), ended before the guest's other processes when the whole VM runs short of memory
  (`OOMScoreAdjust=500`, `transcribe.OOM_SCORE_ADJUST`; the control and API services have `OOMScoreAdjust=-900`, the
  session units 0), at most 64 tasks, files of at most 40 MiB (`LimitFSIZE`: the WAV of 10 minutes at 16 kHz and two
  channels is 38.4 MB; the script decodes with `opusdec --force-stereo`: a mono or stereo stream becomes two channels,
  a family-1 stream (up to 8 channels) is mixed down to two; a family-255 stream is refused by the decoder, no
  transcript), no core dump (`LimitCORE=0`: one would hold the
  audio), no swap (`MemorySwapMax=0`: with the work directory in RAM, whose pages count to the unit's memory, the
  audio and its WAV never reach a disk), 2 threads, `CPUQuota=200%` (`transcribe.CPU_MAX_PERCENT`), `MemoryMax` of 1536 MiB (`transcribe.MEMORY_MAX`, in bytes), ended after 420 s and stopped within 10 s
  more (`TimeoutStopSec=10`, below the guest's grace of 30 s) - measured with the real engine on aarch64; the hardened
  unit was checked on systemd 255 with the engine.
  The script reads the length from the
  Ogg data (`agent_guest.ogg`, run by the unit as a standard-library script: the granule position at 48 kHz of the
  valid page that ends the data - searched from the end within the largest page size, its header fields, its length
  from the segment table and its CRC checked, so an `OggS` inside the audio is passed over) and refuses a voice
  message over 10 minutes, or one without such a page, before anything is decoded; it checks the decoded length again, since the granule position is the sender's word, and `LimitFSIZE`
  bounds the WAV meanwhile (a decoder ended by it, `SIGXFSZ`, is "longer than 10 minutes": only such audio decodes
  that large).
  The audio goes in on stdin, the transcript comes back on stdout; neither reaches a log, the
  journal or a command line.
  The guest checks the session before and again after the transcription, then hands the
  text to the tool exactly as a text of step 1.
- A repeat is not transcribed again: the runner hands a voice message over again with the same event ID after an
  outcome it cannot know or a hold.
  The guest keeps the prompt's text made of the transcript (already cut to the
  prompt's 65,536 characters) in the control process's memory for that event ID and the same audio (SHA-256), at most
  8 (`orchestrator.TRANSCRIPTS_MAX`, the oldest dropped first), and uses none older than an hour
  (`orchestrator.TRANSCRIPT_KEEP_MAX_S`; the runner hands a voice message over again at least 30 s apart plus the
  time of each hand-over, for at most 81 passes; a later repeat is transcribed again): at every voice message's lookup
  and keep, every kept transcript older than that is dropped, whichever voice message it belongs to (between two voice
  messages nothing runs, so an expired one stays in memory until the next).
  It keeps it also after the prompt went out,
  since that answer may be the one
  the runner lost: the repeat sends the kept text, the hub answers `prompt_taken`, and only then (`id_conflict`), or
  after `request_invalid`, is it dropped; the end of the orchestrator, or an import that replaces or removes its
  record, drops every kept transcript, a transcription that ran across such an end keeps nothing (`state_conflict`),
  and a restart of the control process forgets them.
  One hand-over of an event ID runs
  at a time: a repeat while it runs is `409 state_conflict` with the cause `voice_in_progress`, which the runner keeps
  for a later pass, so two transcriptions of one voice message never run at once.
  One transcription runs at a time in
  the guest, across all voice messages (two would share the VM's CPU and memory with the orchestrator): a voice message
  that needs one while another runs is `409 state_conflict` with the cause `transcriber_busy`, and transcribes nothing;
  one whose transcript is kept needs none and goes on.
  The runner then waits 30 s (`inbound.VOICE_HOLD_S`) before it
  downloads and hands the voice message over again, as after every hold that follows a hand-over of a voice message,
  not the 5 s of other holds, and keeps it for that reason up to the guest link's whole voice timeout and one wait
  more (`inbound.VOICE_HOLD_MAX_S`) from the first such refusal since its last hand-over with another outcome (or since
  a restart) - not ended by the 60 passes of every other hold, though these passes count in the update's stored
  passes -, then sends "may not have arrived" after `voice_in_progress` (the former
  hand-over may still send the prompt), or "not delivered" when no hand-over of it had an unknown outcome
  (`transcriber_busy` sent nothing).
  That budget lives in the daemon's memory and starts anew after a restart; the
  update's stored passes do not, and end the hold after 81 passes in all (`inbound.MAX_VOICE_HOLDS`: the 60 passes and
  the 21 waits of one budget; at most 80 hand-overs, as the 81st pass settles it), so a restart never makes it
  endless.
  *Amended 2026-12-24 (ADR-706 §4):* a budget or passes that ran out no longer end a voice message with a text; it is
  kept, its chat told so, and it is handed over again until it is 23 hours old, downloaded at most every 30 seconds and
  ever more rarely (`inbound._space`, at most `inbound.VOICE_HOLD_MAX_S` apart).
  Every fixed text of a voice message after its
  download or hand-over that Telegram refused for the bot's pause is owed (`inbound._VoiceWait.owed`): a pass after the
  pause sends only that text, without a new download or hand-over, however long the pause lasted; such a wait never
  expires by time and is dropped when its update settles, whatever the update reads as then (an account unlinked
  meanwhile too), and at the owner's next update after a record of another bot (the former bot's updates are not
  polled any more).
  It lives in the daemon's memory as well: a restart forgets the owed text, and the next pass
  downloads and hands the voice message over again - the guest answers it again (a transcript it still keeps is not
  transcribed again).
  The update's stored passes bound such repeats across restarts, a crash loop during the download
  or the hand-over too (each such pass is counted before the download starts): 80 hand-overs (81 passes) - a
  voice message without a wait in memory whose stored passes reached 81 (`inbound.MAX_VOICE_HOLDS`) is settled with
  "not delivered" ("may not have arrived" after an unknown outcome) without a download (`inbound._voice_prompt`).
  A
  stop of the owner's bridge, and a retirement of the owner here (the hub names another session), drop the owner's
  waits and owed texts too (`inbound.forget`), and a hand-over still running then leaves none behind afterwards (the
  owner's epoch, `inbound._epochs`).
  The transcript is not kept
  in the runner
  store: the runner tables hold IDs, offsets, states and counters only, never a text (ADR-706 §5, §9), and keeping
  transcripts at rest on the runner device would widen the E-62 deviation.
- The script has four exit codes of its own, and no child's code passes through: 3 means "longer than 10 minutes"
  and nothing else; 65 (`EX_DATAERR`) means "this audio has no transcript" - the Ogg reader, the decoder, the WAV
  reader or the engine failed on it (whisper-cli 1.9.6 exits 10 when it cannot process the audio, 11 when it cannot
  read it), a length is no whole number, or the engine printed nothing; 69 (`EX_UNAVAILABLE`) means the image is
  broken, not the audio - a child could not be run (the shell's status 126 or 127) or the engine could not load its
  model or set up its context (whisper-cli exits 3) -; and 75 (`EX_TEMPFAIL`) means a child - the Ogg reader, the
  decoder, the WAV reader or the engine - was killed (`SIGKILL`: the out-of-memory killer, also one of the whole VM).
  69 and 75 are no verdict on the audio, so a failed call (below).
  None is 1, which `systemd-run` exits itself when
  it cannot start the unit, or 255, a unit that ended abnormally.
  The guest reads the unit's output capped
  at 512 KiB (`transcribe.run_capped`): the rest is read and dropped.
- Model and cost, measured on the build's architecture (aarch64, 4 vCPU, 2 threads, synthetic German and English
  speech): `small` transcribes at a third to two fifths of real time (61 s of German in 20 s, 0.33; 48 s of English
  in 19 s, 0.40; so 10 minutes in about 200 to 240 s, within the unit's 420 s) with about 800 MB of memory; `base` was three times faster but its German was not usable.
  The engine as `install.sh` builds it has `GGML_NATIVE=OFF` and no `-march` or `-mcpu` of its own, so its CPU backend
  is compiled for gcc's default `armv8-a` (`__ARM_ARCH` 8, no dot-product or matrix instructions); measured with
  exactly that build (2026-12-10, aarch64, 8 vCPU, 2 threads, the decoder's call of the script): 81 s of German in
  22.5 s (0.28), 48 s of English in 15.3 s (0.32), below the range above.
  The image grows by 492.2 MB: the model (487.6 MB), the engine (2.8 MB), and `opus-tools` and `libgomp1` with their
  libraries (1.8 MB); measured with the step of `install.sh` in a clean `ubuntu:24.04` on aarch64, after which no
  compiler, `make` or `cmake` is left.
- No transcript from this audio (the script's exit 65, or output whose lines are all the engine's lines for audio
  without speech: a line in brackets, parentheses or asterisks that names silence, music, noise or applause in any
  case and in English, German or another language the model writes, a line of music signs only, or a subtitle credit
  the model invents for silence - `transcribe.NOISE`, `MUSIC_SIGNS` and `INVENTED`, whole lines only) is the guest's `400
  request_invalid` with the cause `untranscribable`, and the chat gets the fixed text that the voice message could not
  be transcribed; audio longer than 10 minutes is the cause `voice_too_long` with its fixed text.
  Nothing was sent in
  either case.
  Running out of time is final as well (`untranscribable`): the unit ran its 420 s (`RuntimeMaxSec`) -
  the same audio would run out of time again.
  Residual risk, stated: that time is measured over the whole call, from
  before `systemd-run` starts the unit, so a unit that failed for another reason after a start so slow that both
  together took 420 s is taken as ran out (`untranscribable`) instead of a failed call that is handed over again.
- A failed call is not a verdict on the audio: `systemd-run` could not be run, the unit did not start, the image is
  broken (exit 69), a child of the script was killed (exit 75), the unit ended with any other status, or the guest's own wait of 450 s (the 420 s and the
  grace of 30 s, counted from before its stop of the leftovers below: that stop is waited for at most 5 s
  (`transcribe.LEFTOVER_STOP_SECONDS`), 10 s are kept for the stop of the unit's own name after the wait ran out, and
  the unit's call gets the rest, at least 435 s - more than the unit's own 420 s and 10 s of stop, so a unit that ran
  its whole time ends by itself and is answered as final; the whole call, that stop included, never takes longer than
  450 s) ran out - which only a hung `systemd-run` or bus, or a start so late that the unit still runs, can
  cause, since the unit itself ends after 420 s and its stop within 10 s more; the unit has a name of its own
  (`transcribe.UNIT_PREFIX` and a random part): a unit that already runs is stopped by its name (`systemctl stop`);
  one that a hung `systemd-run` or bus starts only after that stop is stopped before the next transcription and once
  at the control process's start, with every unit of that prefix left by a former transcription
  (`transcribe.LinuxTranscriber.stop_leftovers`; the guest runs one transcription at a time and stops them under that
  bound, so none belongs to a transcription that runs).
  Residual risk, stated: a unit whose start the bus delivers
  later still, after the next transcription's stop of the leftovers, runs beside that transcription until its 420 s
  (`RuntimeMaxSec`) end it.
  The guest answers `503 unavailable` with the cause `transcriber_unavailable` and keeps
  nothing; the runner holds a voice message for it without a new unknown outcome (nothing was sent) and hands it over
  again, until 5 such answers in a row (`inbound.MAX_UNAVAILABLE_HOLDS`) settle it with "not delivered" - or with
  "may not have arrived" when an earlier hand-over of it had an unknown outcome.
  The poller stops its batch at a held
  update, so the owner's later texts wait behind it: 5 failed calls, not the 60 passes of other holds
  (`inbound.MAX_HOLDS`).
  Another answer of the guest in between starts the count anew; a failed download in between
  (any kind, also `unreachable`) hands nothing over and keeps the count; a restart forgets it, and after 60 passes
  the message is kept with a word to its chat (ADR-706 §4, amendment of 2026-12-24).
  These hand-overs are spaced by the voice hold's 30 s (`inbound.VOICE_HOLD_S`, a wait without a
  budget, `inbound._hold_voice`), as are the holds after a refusal that keeps the update (`not_found`, another
  `state_conflict`) and after an outcome nobody can tell, not the 5 s of other holds, so up to 20 MiB are not
  downloaded every 5 s: at most 60 hand-overs, each at least 30 s plus the time of a hand-over after the one before.
  Since 2026-12-24 the 60 passes no longer end such a message: its chat is told that it is kept, and it is handed over
  again, spaced as before, until it is 23 hours old (ADR-706 §4, `inbound.KEPT_MAX_S`).
  A download that keeps failing and the 5 answers in a row above still end it sooner.
- Residual risk, stated: Whisper may write a word for pure silence (measured: 5 s of silence gave "you"); such a
  prompt reaches the orchestrator with the fixed first line that it is an automatic transcript.

### 4. Download from Telegram (runner, built)
- The Telegram client gains `getFile` and the download of its file path (`GET <API_URL>/file/bot<token>/<path>`), with
  the rules of every call (no URL in a log line or an exception, closed error kinds, the bot's shared `429` pause); the
  path must be plain segments (`FILE_PATH_RE`), and the download is read with a hard cap of 20 MiB
  (`FILE_MAX_BYTES`): a larger answer is `FileTooLarge` and its bytes are not kept - one whose `Content-Length` names
  more is refused before any of its body is read.
  Only the bytes as stored are
  taken: a `Content-Encoding` other than identity is refused (`invalid`) before any of its body is read, so no decoder
  runs and the cap counts the bytes that arrive; the body of a refusal is read as it arrives, never decoded, up to the
  API bound of 4 MiB at most (`MAX_BODY_BYTES`), whatever the file's cap, and every request asks for the bytes as
  stored (`Accept-Encoding: identity`), so Telegram's description stays readable.
- The audio is downloaded only for an update that is handed over now (the session runs, the guest has the change
  `ADR-835`), held in memory for that hand-over only and never written to the runner's disk or log.
  Before any
  download, a voice message whose `duration` is over 10 minutes or whose `file_size` is over 20 MiB gets its fixed text.
  `FileTooLarge` (by `getFile`'s size or by the cap) and Telegram's own refusal of a file that is too big get the
  "too large" text; any other `400` and a `404` of `getFile` or the download (an unknown or expired `file_id`, a path Telegram no
  longer serves; also a `2xx` with `ok: false` and such an `error_code`, and a `getFile` answer without a usable
  `file_path`, `client.FileUnavailable`) the text that the voice message could not be fetched from Telegram and should be sent again
  (`texts.NOT_FETCHED`; the client names the status of a refusal, `TelegramError.status`); a `401` stops
  the bridge (`token_revoked`); every other failure keeps the update without an unknown outcome (nothing was handed
  over) - one that did not reach Telegram or ran out of time (`unreachable`, after up to `DOWNLOAD_MAX_S`) is not
  downloaded again before the voice hold's 30 s (`inbound.VOICE_HOLD_S`) -, bounded by `inbound.MAX_HOLDS`: a download
  that failed in the last of these passes (a server error, a `429`, `unreachable`) gets `texts.NOT_FETCHED`.
  A pass
  while the bot's pause after a `429` holds downloads nothing and counts no pass.
  Each pass that downloads is counted
  in the update's stored passes before the download starts (`inbound._count_pass`): a daemon that crashes during the
  download or the hand-over, again and again, never reaches a hold, so `inbound.MAX_HOLDS` never ends it - it is
  bounded only by `inbound.MAX_VOICE_HOLDS` (81 passes, 80 hand-overs; §3).
- A repeat after an unknown outcome (ADR-706 §4) downloads it again and hands it over with the same event ID, so the
  prompt arrives at most once (but for the residual risk of ADR-706 §4).
- The guest route is `POST /v1/sessions/{id}/orchestrator/telegram/voice` `{audio (b64u), prompt_id}`, the guest change
  `ADR-835` (`src/agent_guest/contract_changes/ADR-835.json`).
  Its schema admits only the base64url alphabet for
  `audio`; the route checks the canonical form (the length, no unused bits set in the last character) before it
  decodes, `request_invalid` with the pointer `/audio` otherwise: `common.json#/$defs/b64u` repeats a group of four
  characters, and checking it in the guest's control process cost about 780 MB more for the largest audio (a test in a
  subprocess keeps the check of that body under 300 MB); the runner hands a voice message only to a guest with
  it and keeps it, as a text for an older guest, on an older golden.
  The runner waits for the guest's worst case - the
  transcription's bound with its grace, the tool's run - and the margin of its answer
  (`guestlink.client.VOICE_TIMEOUT_S`, 580 s; a test keeps the relation), so it never gives up on a guest still within
  its bounds (the guest's stop of the leftovers counts to its 450 s), and the hand-over is bounded as a whole by that
  time (`asyncio.timeout`: one not answered within it is an outcome nobody can tell).
  The poller handles one update
  at a time, so a voice message holds the batch behind it for about 820 s in the worst case: `getFile` (30 s, bounded
  as a whole, `TelegramOptions.timeout`), the download (180 s, bounded as a whole, `client.DOWNLOAD_MAX_S`), the
  hand-over (580 s, bounded as a whole) and the fixed text after it (`sendMessage`, 30 s, bounded per phase of the
  request - connect, write, each read - not as a whole); the store's writes and the hub's status come on top.
  Before
  every update that follows a voice message of
  a batch it asks the hub again whether this device still serves the owner (`bridge.serving`): a device that lost the
  owner during a long hand-over hands nothing more over - no text, no voice message - and confirms nothing more.
  The runner builds the request body (up to 20 MiB as b64u in JSON) in a
  worker thread, never on its event loop.
- Named deviations - an element added next to an existing one, each with its different job:
  - The route `POST /v1/sessions/{id}/orchestrator/telegram/voice` next to `POST …/orchestrator/telegram`: it carries
    audio, not text (a body of up to 28 MiB, `VOICE_MAX_BODY`, against the JSON limit of a text), it is the guest
    change of its own (`ADR-835`), so the runner can tell a guest that transcribes from an older one that takes only
    texts, and it transcribes for up to 420 s before the tool runs; after the transcription it is the text route's
    path (`Orchestrator._telegram_prompt`, shared).
  - The fixed texts `FILES_NOT_YET`, `FILE_TOO_LARGE`, `VOICE_TOO_LONG`, `UNTRANSCRIBABLE` and `NOT_FETCHED` next to
    `TEXT_ONLY` and `NOT_DELIVERED`: each tells the person what to do about one cause (wait for files, the 20 MiB bound,
    the 10-minute bound, speak again or write, send the voice message again because Telegram will not give it);
    `TEXT_ONLY` says a kind is never taken and `NOT_DELIVERED` that the orchestrator could not take a message in time,
    both wrong for these causes.
  - `client.DOWNLOAD_TIMEOUT_S` (120 s) next to `TelegramOptions.timeout` (30 s): a download of up to 20 MiB, not a
    method call with a small JSON answer.
  - `client.DOWNLOAD_MAX_S` next to `DOWNLOAD_TIMEOUT_S`: the latter bounds each read, the former the whole download,
    so a sender that trickles bytes within each read's timeout cannot hold the poller.
  - `inbound.VOICE_HOLD_S` (30 s) next to `bridge.HOLD_S` (5 s), and `inbound.VOICE_HOLD_MAX_S` with
    `inbound.MAX_VOICE_HOLDS` next to `inbound.MAX_HOLDS`: a voice message held after its hand-over (the guest still
    transcribes it or another one, its call failed, a refusal that keeps it, an outcome nobody can tell) or after a
    download that did not reach Telegram or ran out of time is neither downloaded (up to 20 MiB) nor handed over every
    5 s, and one the guest still transcribes is kept for the guest link's whole voice timeout - not ended by
    `MAX_HOLDS`, which counts every pass of the update, also those of its holds before (a guest not ready, a resume),
    and could end the budget of a hand-over that still runs; the stored passes bound that budget across a restart.
    `inbound.MAX_UNAVAILABLE_HOLDS` (5) next to `inbound.MAX_HOLDS` (60): the owner's later texts wait behind a voice
    message whose transcription's call keeps failing, so it is settled after 5 such answers in a row.
  - `guestlink.client.TRANSCRIBE_TIMEOUT_S`, `TRANSCRIBE_GRACE_S` and `VOICE_TIMEOUT_S` next to `TELEGRAM_TIMEOUT_S`:
    the voice route transcribes (up to 420 s and a grace of 30 s, the guest's `transcribe.TIMEOUT_SECONDS` and
    `GRACE_SECONDS`, a test keeps them equal) before the tool's run that `TELEGRAM_TIMEOUT_S` bounds with the margin
    of the answer; `VOICE_TIMEOUT_S` is their sum.

### 5. Limits (D-835-3)
- 20 MiB per file (`agent_runner.telegram.client.FILE_MAX_BYTES`, Telegram's download limit; below
  `attachment.MAX_BYTES`), checked by the runner and again by the guest (`transcribe.MAX_AUDIO_BYTES`).
  Telegram names
  this bound "20 MB", and so does the fixed text to the person (`texts.FILE_TOO_LARGE`); everywhere else it is one
  bound, 20 MiB.
- The transcript within the existing prompt limit (`tasks.PROMPT_MAX`, 65,536 characters with the first line; a longer
  one is cut with a fixed note).
- **New bound: 10 minutes per voice message** (`agent_runner.telegram.media.VOICE_MAX_SECONDS`, the guest's
  `transcribe.MAX_SECONDS`; a test keeps them equal).
  Its job: 20 MiB of Opus are many hours of speech, and the
  transcription costs the orchestrator VM's CPU; 10 minutes take about 200 to 240 s (German and English measured,
  §3).
  The guest's transcription bound of 420 s
  (`transcribe.TIMEOUT_SECONDS`) is about twice that measured time (1.75 to 2.1 times of 200 to 240 s).

### 6. Security and the open deviations
- Authorization, token protection and data separation are those of ADR-706: only a linked account's private chat, the
  token opened only on the serving device, never in a session, VM, log or the hub.
  The hub sees nothing new: the
  transcript travels inside the sealed prompt like a text.
- No added permission: `ORCHESTRATION_WRITES`, the relay's `relay_allowed`, `relay.SESSION_ALLOWED` and the profile
  `orchestrator` are unchanged; the voice route is the guest's, not the model's; the engine runs without network and
  without access to the agent's keys.
- E-62 / ADR-538 (ADR-706's open deviation; where the token is opened stays the owner's open decision of ADR-706,
  options A or B): step 2 widens it - the runner device downloads the audio with the token and carries it to the guest, as it
  carries the texts.
  Its end is the same (the central executor, at the latest P6; the content under ADR-538 §4a / P7).
- E-57 stays open as in ADR-706: Telegram sees the voice messages the user sends.
- E-66: nothing is deleted at the hub; the runner's rows still hold IDs and states only (no migration); the decoded
  audio exists only in the unit's private work directory in RAM while it runs.

## Consequences
- Runner: `telegram.client` (`getFile`, `download`), `telegram.media`, `telegram.inbound` (the verdicts `VOICE` and
  `FILES`), `telegram.texts` (five new fixed texts, the text-only wording), `guestlink.client`
  (`orchestrator_telegram_voice`); no migration.
- Guest: `agent_guest.transcribe`, `Orchestrator.telegram_voice`, the route and its contract
  (`contracts/guest/orchestrator-telegram-voice.request.json`), the guest change `ADR-835`.
- Image: whisper.cpp and the model, pinned in `images/versions.json` and built and installed by `install.sh`, which
  also installs Ubuntu's package of the decoder (not pinned); the script `transcribe.sh`.
- Hub, web, agent tool: unchanged.
- Tests: complete line and branch coverage of the changed modules with real PostgreSQL; Telegram (`getFile`, the
  download) and the engine are fakes in every test; the image's script runs against stub binaries, and in the guest's
  Linux tests with the real decoder and in the real systemd unit.

## Alternatives considered
The options of D-835-1 not taken: the engine on the runner device (widens the E-62 deviation: the runner would process
content), an audio-capable model through the platform's OpenRouter access or a dedicated paid speech-to-text provider
(both paid per use, the audio goes to a third party), no transcription.
The model `base` (faster, poor German).
For
files, the options of §2.
Joining an album into one prompt was rejected: it needs a buffer and a window on the runner
for no gain in the conversation.

## Deviation from DESIGN.md
None beyond ADR-001.
The deviation from E-62 / ADR-538 is ADR-706's, widened as §6 says.
