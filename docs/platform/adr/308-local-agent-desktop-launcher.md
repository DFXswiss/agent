# ADR-308: Local agent from a desktop icon, one tmux session operated locally and in the browser

Status: Accepted (2026-11-30)

- [KONZEPT](../KONZEPT.md): [E-47](../KONZEPT.md#e-47), [§6 Punkt 7](../KONZEPT.md#k-6-b7), [E-43](../KONZEPT.md#e-43), [§3 Punkt 5](../KONZEPT.md#k-3-b5), [§10](../KONZEPT.md#k-10), [Idee 35](../KONZEPT.md#k-idee-35)
- Deviates from DESIGN.md: no
- Summary: Local agent from a desktop icon: `agent-platform local install` puts `DFX Agent.command` on the desktop; each double click creates a task with a local main session on the own Mac (ADR-074) and a new tmux session running the user's Claude Code, opens Terminal and attaches; the runner adopts the tmux session, records it as `session.terminal` and types the starter's signed `session.input` events from the browser; supersedes the read-only terminal of ADR-016 and ADR-105 for local sessions only

Decision for [E-47](../KONZEPT.md#e-47) (package LCL-01). For **local sessions only** it supersedes the read-only rule
of [§6 Punkt 7](../KONZEPT.md#k-6-b7) and [E-43](../KONZEPT.md#e-43) as decided in
[ADR-016](016-stored-read-only-terminal.md) ("there is no terminal input path") and
[ADR-105](105-claude-code-view-as-task-default.md) §3 ("Nothing reaches the terminal as a keystroke"). It adds a
session that runs on the user's own Mac outside a Lima VM next to [§3 Punkt 5](../KONZEPT.md#k-3-b5), and it is not
a platform session in the sense of [§10](../KONZEPT.md#k-10): following [A3](../KONZEPT.md#a-3) the execution ban
covers platform sessions, not the user's computer. Sessions in platform VMs keep §6 Punkt 7, E-43, ADR-016, ADR-105
and §10 unchanged. (Numbered after its pull request, `adr/README.md`.)

## Context
- The client wants an icon on the macOS desktop: every double click starts Claude Code in a new, independent tmux
  session on the local computer, opens the local terminal and registers the session at agent.dfx.swiss, where it is
  visible and can be watched **and operated interactively**; both surfaces work on the same tmux session. Closing the
  terminal window leaves Claude Code running, sessions can be reopened, several run in parallel; choosing an existing
  session at start is not part of V1.
- Pieces that exist: the own Mac as an execution device of the organization, installed by `agent-platform device
  add --this-computer`, whose runner runs as the Mac's owner account ([ADR-074](074-own-device-without-terminal.md),
  [Idee 35](../KONZEPT.md#k-idee-35)); the tmux wrapper and the asciicast recorder of the guest
  (`agent_guest/tmux.py`, `agent_guest/recorder.py`, ADR-016); `session.terminal` events sealed by the device and the
  xterm.js view of ADR-105; the runner's extension points for reconcile steps, daemon tasks, inbox consumers and the
  hub's device-state sections ([ADR-027](027-work-package-conventions.md), [ADR-039](039-runner-inbox-consumers.md));
  `POST /v1/tasks` with a placement ([ADR-075](075-resource-choice.md)); the agent tool's task commands
  ([E-04](../KONZEPT.md#e-04)).
- Only a device may author `session.terminal` ([04-crypto.md](../spec/04-crypto.md) §4.3), and a keystroke path into
  a session needs an author the device can verify. Claude Code on macOS keeps its login in the user's login keychain,
  which a LaunchDaemon cannot reach; a process started from the user's terminal can.

## Decision
1. **Where it runs.** A local session runs Claude Code directly on the user's Mac, as the user, in a tmux session of a
   private tmux server of that account – no Lima VM, no sandbox, no platform harness, no hooks, no model gateway. It
   uses the user's own Claude Code and its own login (the `claude` on the user's `PATH`, else the host Claude Code of
   the device installation). The Mac must be an own device of the organization (ADR-074) assigned to the workgroup;
   its runner runs as the same account and therefore reaches the same tmux server. Billing: own hardware and own model
   access, no DFX charge ([Idee 45](../KONZEPT.md#k-idee-45)); local sessions take no VM slot and no capacity.
2. **The desktop icon.** `agent-platform local install` writes `~/Desktop/DFX Agent.command` (0755), a short shell
   script that runs `agent-platform local start --attach` by its absolute path. macOS opens a double-clicked `.command`
   file in a new Terminal window, so the local terminal opens by itself. What is missing is triggered, not explained
   ([E-05](../KONZEPT.md#e-05)): without tmux the command installs it with Homebrew; when this Mac is no device yet
   it runs `device add --this-computer` (one macOS dialog, ADR-074).
3. **A double click** (`agent-platform local start`) always creates a new task and session, never offers existing ones:
   1. the device of this Mac from the installation's public state (`state.json`), the workgroup (`--wg`; default: the
      organization's default workgroup when the device is assigned to it, else the only workgroup it is assigned to);
   2. `POST /v1/tasks` with only the sealed `task.meta` (title `Local session <local time>`), `placement:{device_id}`
      and `local_session: true`; the hub answers task and main session;
   3. one tmux call on the private socket creates the detached session `s-<session_id>` running Claude Code in the
      current directory and sets the session options `@dfx_task` (task ID) and `@dfx_user` (the signed-in user);
   4. with `--attach` the process becomes `tmux attach-session` to it. Closing the Terminal window only ends this
      client; the tmux server and Claude Code keep running.
4. **The private tmux server.** Socket `/tmp/dfx-agent-<uid>/tmux` in a directory of mode 0700 owned by the account
   (refused when it is a link, owned by anybody else or open to others); the tmux binary is the first of the Homebrew
   and system paths that exists (the runner's LaunchDaemon has no Homebrew on its `PATH`). Both live in one module,
   `agent_runner/localsessions/host.py`, which the agent tool and the runner import; every tmux call goes through the
   guest's `Tmux`.
5. **Reopen, list, parallel.** `agent-platform local list` lists the local sessions of this Mac (session, task,
   attached terminals); `agent-platform local open <session>` attaches the current terminal, or – without one – opens a
   Terminal window that attaches. Every session is its own tmux session, so any number run side by side, and one tmux
   session may have several clients. The task page names the reopen command.
6. **Hub.**
   - `POST /v1/tasks` with `local_session: true` needs exactly the `task.meta` event and `placement.device_id` without a VM
     (`400 request_invalid`, pointer `/local`). The device must pass the placement check of every task
     (`agent_hub.placement.service.check`: a candidate of the workgroup), be an org device and have been enrolled by
     the caller (the creator of its enrollment invitation) – else the same `403 placement_forbidden`. The task's main session is created `requested`, placed on that device without the
     scheduler, `local = true` (new column of `hub.session`), `triggered_by` the caller; no placement is stored on the
     task; audit `task.create` with `local: true`; the device gets `session.start`. A replay must repeat `local_session` and
     the device.
   - Local sessions are not part of the device state's `sessions` (a runner without this package never starts a VM for
     one); the new section `local_sessions` lists the device's live local sessions
     `{session_id, task_id, org_id, wg_id, state, owner_id}`. The session JSON carries `local_session`.
   - Event kind **`session.input`** (scope wg, author user, header `task` and `session` set like the device's
     `session.*` kinds, `ref` empty; body `{data}` with 1–4096 characters, the text a terminal emulator produces for
     typed keys). `POST /v1/sessions/{session}/input {event}` (`task:write`) stores it when the session is local, on a
     device and not ended (`409 session_ended`) and the author is the session's `triggered_by` (`403 input_forbidden`);
     every other reader of the workgroup keeps the read-only view. The device learns of it with the usual `events`
     hint and pulls it like every event; the hub never sees the keys in plaintext
     ([ADR-003](003-zero-knowledge-hub.md)).
   - `POST /v1/sessions/{session}/control`: `interrupt` presses Escape in the pane, `stop` ends the tmux session.
   - A prompt (`POST /v1/tasks/{task}/prompts`) to a task whose local main session has not ended is refused
     (`409 session_local`): a local session takes keys, not prompts. After it ended, a prompt starts a platform session
     as for every task.
7. **Runner** (area `agent_runner/localsessions/`; the VM session service never sees a local session):
   - Reconcile step (order 55): a desired local session is **adopted** once its tmux session exists on the private
     socket with `@dfx_task` = its task and `@dfx_user` = its owner – then its recording starts and a `requested` one
     reports `working`. One that does not appear within 60 s fails (`agent_start_failed`). `stopping` ends the tmux
     session and reports `stopped`; a tmux session that ended (Claude Code exited, the user ended it, the Mac
     restarted) reports `stopped`; a local session the hub no longer lists is no longer recorded, its tmux session
     stays (it belongs to the user). The runner never creates a tmux session: only the account at the Mac does (B2: a
     hostile hub cannot start anything on the Mac).
   - Recording reuses the guest's `TerminalRecorder` (`tmux pipe-pane` into a FIFO below the runner's `tmp/`,
     asciicast frames, the same quiet/age/size bounds) with the pane's current size as `cols`/`rows`; the daemon task
     `local-sessions` turns the bodies into `session.terminal` events through the runner's `session_event` and
     `split_terminal`, as for VM sessions.
   - Inbox consumer `session.input`: only a verified event (E1–E5, wg write at `lh`) whose author is the session's
     owner checked at the adoption, for an adopted session, whose signed time is at most 60 s from the device clock and
     whose event ID was not typed before (kept in memory; the time window covers a restart) is typed with
     `tmux send-keys -l`. Everything else is dropped with a fact line.
8. **Web.** For a local session the Claude Code tab ([ADR-105](105-claude-code-view-as-task-default.md)) is a real
   terminal for the session's starter while it lives: the xterm.js screen takes the keyboard and paste
   (`disableStdin: false`, `onData`), its typed data is collected for at most 40 ms and sent as one `session.input`
   event, in order; there is no separate input box and no prompt composer (also not in the chat), Esc is a key of the
   terminal. Every other reader sees the screen read-only with a line saying so. The screen follows the `cols`/`rows`
   of the newest terminal event (the local window decides the size). A line below the screen names the reopen command.

## What stays different from a platform session
- No chat transcript: the chat tab shows the task and its events, the conversation is in the terminal (V1).
- No platform tools inside the session (it is the user's own Claude Code; the agent tool works there as everywhere).
- No context checkpoint, no resume on another device ([Idee 44](../KONZEPT.md#k-idee-44) covers cloud sessions), no
  idle suspend; the session lives as long as its tmux session.
- Keys typed in the browser are stored as sealed events like prompts (audit, [§6 Punkt 4](../KONZEPT.md#k-6-b4)):
  every reader of the workgroup can read them, so a secret typed into the terminal is as visible as one in a prompt.

## Consequences
- Contracts: `session.input` (event schema, kinds and author tables of hub, runner and web), `local_session` in
  `tasks-create.request` and the session row, `local_sessions` in `device-state.response`, the input route, four
  error codes; change note `contracts/changes/E-47.md`.
- Hub migration `hub.session.local_session`.
- Specification: [03-api.md](../spec/03-api.md), [04-crypto.md](../spec/04-crypto.md),
  [05-runner.md](../spec/05-runner.md) §18, [06-web.md](../spec/06-web.md) §5.2a,
  [11-agent-access.md](../spec/11-agent-access.md).

## Alternatives considered
- **The session in a Lima VM of the Mac** (like a cloud session): the local terminal would need a shell into the VM,
  and Claude Code there has neither the user's files nor the user's login; "vollständig auf dem lokalen Rechner"
  means the user's environment.
- **The runner starts the tmux session**: its LaunchDaemon cannot reach the login keychain, and a hub could make the
  Mac start sessions; only the user's own click does.
- **The user authors `session.terminal`** (no device): changes the author rule of every session event and leaves
  nobody on the Mac to type the browser's keys.
- **Keystrokes as unstored WebSocket frames:** no history, no audit, and the hub would relay plaintext.
- **Anyone with workgroup write may type:** typing into a local session runs commands on somebody's own Mac with their
  rights; only its starter may.

## Deviation from DESIGN.md
None beyond ADR-016 (whose "no terminal input path" this decision lifts for local sessions only).
