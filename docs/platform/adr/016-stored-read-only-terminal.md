# ADR-016: Stored, read-only terminal view

Status: Superseded by [E-46](../KONZEPT.md#e-46) (2026-12-01; accepted 2026-11-21)
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): the ban on typing into a session's terminal ("there is no terminal input path", "read-only") is removed by the owner's decision; text typed into a session's tmux pane is accepted as a turn without author (05-runner.md §5.4; changed 2026-12-05 by [E-58](../KONZEPT.md#e-58): such a turn acts for the one person attached writing to the pane, [ADR-680](680-typed-turn-acts-as-the-attached-writer.md)). Changed the same day by [ADR-484](484-cloud-task-window.md): the local session's text messages are gone with the local session. The text below is the decision as it was.

- [KONZEPT](../KONZEPT.md): §6, §13, [E-46](../KONZEPT.md#e-46)
- Deviates from DESIGN.md: yes (§17, §19.4, §23, §25.9, §25.10)

> **Superseded (E-46, 2026-12-01).** The platform stores and transmits text only. The terminal recording of this ADR
> (tmux `pipe-pane`, asciicast `terminal.cast`, the event kind `session.terminal`, the xterm.js view and its history)
> is removed in guest, runner, hub and web, and the stored recordings are deleted
> (`contracts/changes/E-46.md`). The view of a session shows its **text protocol**
> (prompts, outputs, tool calls with their results, hook decisions, file changes). What stays of this ADR: there is no
> terminal input path - no hub endpoint, frame or guest endpoint accepts keystrokes; prompts are signed `prompt` events
> delivered by the runner (the text messages of a local session, `session.input` of
> [ADR-308](308-local-agent-desktop-launcher.md), are gone with the local session, [ADR-484](484-cloud-task-window.md));
> the platform controls are `interrupt` and `stop`. The text below is the original decision.

## Context
- KONZEPT §6: an additional native Claude Code session view with complete live terminal output **and history**, explicitly read-only; prompts only via the chat view. §13: same for subagent sessions.
- Legacy: terminal bytes are ephemeral (64-chunk ring in hub memory) and the hub relays `control` frames with arbitrary `command` and keyboard `input`.
- Spike B: tmux `pipe-pane` → asciicast v2 recorder; read-only tmux clients cannot type; typed text in the pane is refused by the UserPromptSubmit hook.

## Decision
- Each session runs in a root-owned tmux server inside the VM (160×48); output is recorded as asciicast v2 output frames (incremental UTF-8 decoding, monotonic offsets across recorder restarts), journaled, encrypted by the runner as `session.terminal` events (≤ 64 KiB, flushed every 100 ms) and stored at the hub like all events.
- The web client renders live frames and full history with xterm.js with input disabled.
- **There is no terminal input path**: no hub endpoint, WebSocket frame or guest endpoint accepts keystrokes. Platform controls are limited to `interrupt` and `stop` (`POST /v1/sessions/{id}/control`). Prompts are delivered only by the runner after verification of a signed `prompt` event.

## Consequences
- Terminal history survives hub restarts and is readable by workgroup readers.
- Storage grows with terminal volume (no retention limit in v1; measured in M3).

## Alternatives considered
Ephemeral relay (no history), stream-json transcript rendering only (not native view), owner typing via signed commands (contradicts read-only).

## Deviation from DESIGN.md
Yes: §17 (control `input` frames; terminal bytes not stored), §19.4 and §23 (ephemeral terminal bytes), §25.9 (session log masked but readable at the hub) and §25.10 (typing into sessions through the hub).
