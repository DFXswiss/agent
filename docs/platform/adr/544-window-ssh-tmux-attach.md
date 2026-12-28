# ADR-544: The window of a cloud task is a real tmux attach over OpenSSH to the session's pane, relayed through the hub

Status: Accepted (2026-12-03); stacked on the E-52 change of ADR-484 (pull request #505); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)
(2026-12-05): a typed turn acts as the agent of its task, its writer is named in the audit.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): "Files into the window" - with P7 the files are fetched, opened and sealed to the session's guest like the attachments of a prompt, and the runner device carries ciphertext (§4a).
The SSH stream of the window stays end to end between the person and the VM.
Until then this decision holds as written.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the idle time of a session (`SESSION_IDLE_SECONDS`) is the hub's `idle.session_s`, sent in the device state's `decisions`.
Amended by pull request #3390: a session of the second agent program has the same window (section "Both agent programs").

- [KONZEPT](../KONZEPT.md): [E-56](../KONZEPT.md#e-56), [E-51](../KONZEPT.md#e-51), [E-52](../KONZEPT.md#e-52), [E-46](../KONZEPT.md#e-46), [E-49](../KONZEPT.md#e-49), [E-50](../KONZEPT.md#e-50), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: `window new` starts a task whose main session waits without a first prompt, and `window open` puts this terminal into its Claude Code:
  the person's own `ssh` connects through a loopback bridge of the agent tool, a tunnel of the hub (the VNC relay of ADR-106) and the device to one `sshd -i` started in the session's VM for this connection, whose forced command is `tmux attach` (read-only for a reader) to the session's pane.
  SSH is the end-to-end encryption; the hub and the device pass on bytes they cannot read and store nothing.
  The key of a connection is made by the tool for it and goes with it; the hub checks the person's right on the task.

Decision for [E-56](../KONZEPT.md#e-56).
(Numbered after its pull request, `adr/README.md`.)

## Context
- The owner used to run Claude Code on a remote Mac with a short script: SSH, `tmux attach`, the real TUI locally,
  everything executed remotely; it worked at once.
  The window of [E-51](../KONZEPT.md#e-51) (ADR-484) shows a text log
  with an input line; a screen stream of our own was planned (pull request #537).
  The owner chose the remote-Mac way
  for the platform: "ja das will ich!" - Claude Code on the platform's subscriptions, the person's computer attached by
  SSH to the tmux in the cloud VM, nothing rebuilt.
- What exists: Claude Code runs in a tmux pane `s-<session>` of the guest's root tmux server (`agent_guest.tmux`);
  typing into it is allowed and a typed turn is accepted ([E-52](../KONZEPT.md#e-52), #505); the hub relays end-to-end
  encrypted WebSocket records between a person's client and a device for a device request (`vnc.open`, ADR-106:
  `agent_hub.vnc.relay`, `agent_runner.vnc.tunnel`, the agent tool's `wsclient`); device requests are sealed to the
  device and signed by the person or the person's agent; the runner reaches a VM with `limactl shell`; the Lima user's
  sudo is reduced to fixed commands (`sudoers.in`).
- The VMs are not reachable from outside; the platform opens no port (ADR-106 "Alternatives").

## Decision
1. **Transport: SSH inside the existing tunnel.**
   The agent tool sends the device request `terminal.attach {session,
   window, public_key}` (slot = the window, so windows run side by side and a reconnect replaces its own former
   connection).
   The device answers `{step: "terminal", key, host_key}`: a fresh tunnel key and the VM's SSH host key
   for these connections (`agent-guest-attach.sh hostkey`), both sealed to the requester.
   The tool listens on
   `127.0.0.1` only, starts the person's own `ssh` against it and joins that one connection with the hub's WebSocket
   `GET /v1/sessions/{session}/terminal/{request}`; the device joins `GET /v1/device/terminal/{request}` and, once
   paired, starts in the VM `agent-guest-attach.sh sshd SESSION ACCESS KEY` over the VM's `limactl shell` and joins its
   standard input and output with the tunnel.
   The hub's relay is the one of the VNC tunnels (`agent_hub.vnc.relay`,
   generalized for the pairing text and the audit names); the records are those of `agent_runner.vnc.tunnel`; the
   tool's local end is `agent_platform.vnc.join` (with the starter and the check of the pairing message), with the
   time limits of the VNC viewer; the VNC viewer itself has its own local end, which first takes the one-time password
   (`agent_platform.vnc.bridge`).
2. **The VM side: one `sshd -i` per connection, a forced command.**
   `agent_guest.attach` writes a private directory
   below `/run/agent-guest/attach` with an `sshd_config` and the one allowed key (`restrict,pty,command=...`) and runs
   `sshd -i`: public key only, only `root` and only with the forced command (`PermitRootLogin forced-commands-only`,
   `ForceCommand`), no forwarding of ports, agents, X11 or tunnels, no user rc, no environment from the client, no PAM,
   nothing listens.
   The forced command attaches to exactly that session's pane: `tmux -u attach-session -t =s-<id>`,
   for a reader `-r -f read-only,ignore-size` (a reader's keys are not taken and its size does not count) and a line
   that says so.
   Before it attaches, the server's key tables are reduced to detach, scrolling, selecting and copying
   (`attach.KEY_TABLES`): no command prompt, no new window or pane, no menu, no session chooser, no `run-shell` - a
   client can only type into its pane.
   The directory goes when the connection ends.
3. **Rights: the hub decides, as for every prompt.**
   The client end joins only for the request's own user (the person
   or the person's agent: [E-49](../KONZEPT.md#e-49)), a session of the task (since the change of 2026-12-04 below any
   session, a subagent's as well as the main session; before, only the main session) that
   runs on the request's device and has not ended, and a person who may read its task (`task:read`, a support release
   included at the hub; the device checks the read right in the verified org log before it wakes the session);
   `write` when the person may write it (`task:write`, a support `write` release included, as for prompts), else
   `read`.
   Both ends get `{"type":"paired", "session", "access"}`; the device refuses a pairing that names another
   session than its request and starts `sshd` with that access.
   A person who may not read the task is refused before
   anything is relayed; a device that does not serve the person never gets the request (`device_not_assigned`).
4. **Keys and credentials ([E-50](../KONZEPT.md#e-50)).**
   The tool makes a fresh Ed25519 key for every connection and
   keeps it in a private temporary directory only while the connection lasts; the VM accepts it only for that one
   `sshd`.
   The host key lives in the VM (`/var/lib/agent-guest/attach`) and reaches the tool only inside the sealed
   device response, so `ssh` checks the VM end to end (`StrictHostKeyChecking yes`, own known-hosts file).
   Nothing has
   to be copied to any device; another computer of the person works the same once its agent tool is paired (the open
   deviation of ADR-484 for E-50 is unchanged).
5. **A main session that starts without a prompt.**
   `POST /v1/tasks` takes `start: true` with only `task.meta`: the
   main session is created and placed as for a prompt and starts Claude Code without an initial prompt (the runner
   already supports that: `prompts.first`), so `window new` asks nothing.
   Such a session waits in `prompt_delivering`
   for the person; the hub's watchdog leaves a main session in `prompt_delivering` alone while it holds no prompt of
   the queue (`failover.watchdog.at_terminal`): its start is done and it is no stalled delivery; without a terminal
   on it the runner suspends it after the idle time (section "A window nobody types into").
   Once a prompt reaches it,
   its delivery counts from the prompt's arrival (`failover.watchdog.delivering_since`).
6. **Typed turns do not consume prompts.**
   A turn started by typed text is reported `working` with the reason
   `typed_prompt` (`agent_runner.sessions.journal.turn_reason`: an accepted prompt that the runner never delivered), and
   the hub does not count such a turn as a delivered prompt (`agent_hub.sessions.prompts`).
   Before, the first typed
   turn made the hub take the next prompt a person sent through the platform as delivered, and it never reached the
   session.
7. **The session stays while a person is on it.**
   The runner does not suspend an idle session while a terminal
   is attached to it (`agent_runner.terminal.attached`), and its idle time counts from when the last terminal left,
   also for an attach between two of its rounds (`attached.touched`); a session that was suspended meanwhile is woken
   without a prompt when a window opens (`Deliverer.wake_session`; a subagent's since the change of 2026-12-04 by
   `subagents.turns.Turns.wake_child`), and the window attaches once its pane is there.
8. **Lifetime.**
   A `terminal.attach` request lives 12 hours (hub `TTL_BY_KIND`, runner `EXPIRY_BY_KIND`); then the
   window connects again by itself, as after sleep or a lost network.
   `Ctrl-b d` detaches and ends the window; when
   the session's pane ends, the window waits for the task's next session.
9. **The window** (`agent_platform.window`): `window new` (no question; one task ID for every try, looked up after a
   lost answer before it is sent again, as in ADR-484, so a retry never starts a second session; a repeated
   `POST /v1/tasks` with `start` answers only a task that has its main session, else `id_conflict`), `window open` (attach loop, one line while
   Claude Code starts, the situation in words while there is none), `window log` (the text log, unchanged),
   `window install` (no tmux is installed any more: the computer only needs `ssh`).
   The two panes of ADR-484, the tmux
   server of the windows, `window input` and `window list` are gone.
   Feature `terminal` of the runner: the window asks
   only a device that announced it and says otherwise that the device runs an older runner.
10. **Files into the window** (changed 2026-12-04, pull request #634; [E-56](../KONZEPT.md#e-56), Nachtrag
    2026-12-04): see the section of that name below.

## Files into the window
The owner dragged a screenshot into the window and Claude Code in the VM answered that it cannot open the Mac path
(`/var/folders/.../Bildschirmfoto ....png`): the path exists only on the Mac, and Cmd+V of an image does nothing
because Claude Code reads the VM's clipboard.
Asked whether dragging and pasting images should simply work, the owner
said "ja".
Now:

1. **Where the keys are looked at.**
   For a device that announces `terminal.files`, the window starts `ssh` on a pseudo
   terminal of its own (`agent_platform.ptyrelay`: raw mode once `ssh` put its pseudo terminal into raw mode, so Ctrl-C
   interrupts a connection that is still being set up as before; resize; the window's own lines on the last row) and
   passes the person's keys through `agent_platform.windowfiles.Filter` before they go to `ssh`.
   A drag in macOS
   Terminal types the files' paths, shell-escaped or quoted, followed by a space, inside the bracketed-paste markers
   (Claude Code asks for them, tmux passes that on) or as one read of plain text.
   A paste whose whole text is one or
   more absolute paths of regular files on this computer is a drag; anything else goes on unchanged, also a path that
   does not exist, a directory, text around a path, a path typed key by key and the first plain read after the window
   waited for an upload or the clipboard (the keys typed meanwhile arrive in it together).
   For another device nothing changes:
   `ssh` runs on the terminal itself.
2. **Pasting an image: Ctrl+V.**
   Cmd+V of an image types nothing in Terminal, so nothing of it reaches the window.
   Claude Code's own key for pasting an image is Ctrl+V; it reaches the window as the byte 0x16.
   With an image on the
   Mac's clipboard (`osascript`, `the clipboard as «class PNGf»`) the window writes it to a private temporary file
   (`clipboard-<time>.png`, removed after the upload) and handles it like a dragged file; without one the 0x16 goes on
   unchanged.
3. **The way to the VM: a follow-up of the window's own request.**
   Of the two ways - the attachment delivered into the
   workspace, or a new device request - the simplest that keeps the rights and the sealing is the first one on the
   request that is already open: the files are sealed under the workgroup key and uploaded as prompt attachments
   (`agent_platform.attachments`, ADR-109: the hub sees ciphertext, checks `task:write` as for `task prompt --file`,
   and the same limits apply: at most 10 files, none empty or above 32 MiB), then named in a follow-up
   `{session, files}` of the connection's `terminal.attach` request (sealed to the device, signed by the person).
   No
   request kind, no hub route and no migration is added; the hub accepts a follow-up only while the root is active.
   The
   device answers it for a connection with `write` access only: `Deliverer.place_files` fetches, checks and opens the
   files like the files of a prompt and imports them into `attachments/window-<follow-up id>/` of the workspace (the
   guest's `files/import`); the answer `{step: "files", paths}` names their paths in the session's sandbox.
   A reader's
   follow-up is `failed forbidden`.
   No answer to a follow-up is `final`: the hub ends the whole chain on a final
   response, and the connection with it.
4. **The pane** gets those paths instead of the Mac paths as one bracketed paste, so Claude Code takes an image as an
   image and another file by its path.
   While the upload runs, the window says so on the last row; a refusal (too many,
   too large, unreadable, a reader's window, no answer within 120 s, a temporary file this computer cannot write) is
   one plain line there, cut to the terminal's width and starting with "Nothing was put into the session.", in the
   words of the window's other failures (`window.problem`, `errors`), and nothing is typed.
   Keys typed meanwhile wait
   and follow in their order; should the filter fail unexpectedly, the keys go on as typed.
5. **Unrecorded (E-46).**
   Only the files go through the attachment path.
   The terminal's bytes are passed on, looked at
   only on the person's computer for a drag or Ctrl+V, and stored or sent nowhere else; the device logs the number of
   files placed, never a name or content.

## Security reasoning
- **Who can connect:** only somebody whose request the hub stored (signed by the person or the person's agent, for a
  device that serves the person) and who then joins the tunnel with the same identity and a right on the session's
  task.
  The device trusts the hub's access decision as it trusts its queue of prompts: the hub is the authority on
  rights (03-api.md section 3); a hub that lied could only grant what a prompt of that person could do as well.
- **What a connection can do:** type into one pane of Claude Code, which runs inside the session's sandbox under the
  platform harness and hooks ([§10](../KONZEPT.md#k-10) unchanged); a typed turn acts as the agent of its task like
  every turn and names the attached writer in the audit (changed 2026-12-05 by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md), [E-72](../KONZEPT.md#e-72)).
  It gets no shell in the VM, no port or agent forwarding and no other session: `ForceCommand` and the key
  option `command=` fix the program, `restrict` removes every forwarding, the reduced key tables remove tmux's command
  prompt, menus and windows.
  A reader's client is read-only in tmux itself.
- **What the platform sees:** the hub and the runner pass on SSH's ciphertext inside the tunnel's AES-GCM records
  (ADR-106: numbered, so a dropped, repeated or reordered record ends the tunnel).
  They log that a connection existed,
  for whom, how long and how many bytes (`terminal.connect {session_id, access}`, `terminal.close`), never content.
  Nothing of the screen or the keys is stored anywhere ([E-46](../KONZEPT.md#e-46): only recording and storing are
  forbidden, clarified 2026-12-04; the live transmission of [E-56](../KONZEPT.md#e-56) stores nothing).
- **Rights before anything happens on the device:** before the device wakes a suspended session or says whether it
  runs there, it checks the requester's right to read the session's task in the verified log of its organization
  (`agent_runner.terminal.requests.readable`); without it the answer is `no_terminal`, as for a session that is not
  there, and nothing is resumed.
- **Rights while the tunnel is open:** the hub checks the person's right again every minute
  (`agent_hub.terminal.routes.RECHECK_SECONDS`) and closes the tunnel when the person may no longer read the task or
  the access changed (a lost `task:write`, an ended support release), and also when the check itself fails (the
  database away): it fails closed; the window asks again and gets what the person
  may do now.
- **sshd's own needs:** `sshd -i` refuses to start without its privilege separation directory (`/run/sshd`), which only
  a running ssh service of the VM would otherwise make; the helper makes it (`attach.PRIVSEP_DIR`).
  The VM's host key
  is made under a temporary name and linked into place, so two first connections at once never overwrite each other's
  key.
  A tmux client that fails while the pane is still there ends with `FAILED`, so the window connects again instead
  of taking it for a detach.
- **A mode left behind:** a person who scrolled leaves the pane in tmux's copy mode, where keys go to the mode; the
  guest ends any mode before it types a prompt or an interrupt (`agent_guest.delivery.TmuxPane.leave_mode`).
- **Keys:** a connection's private key exists only on the person's computer for the time of the connection; a stolen
  one is worthless afterwards (its `sshd` is gone).
  The host key never leaves the VM unsealed.
- **Files into the window:** a file reaches the session only after the person's own drag or Ctrl+V; the upload needs
  `task:write` at the hub and the placement a `write` connection at the device, so a reader places nothing.
  The file
  travels sealed under the workgroup key (as a prompt's), the device opens it with the key of the session's workgroup
  (a file of another workgroup does not open) and imports it with the guest's import rules into the session's own
  workspace.
  The paths typed into the pane hold no space, quote or control character (checked by the window).
- **The Lima user's new sudo rule** allows exactly `/usr/local/sbin/agent-guest-attach.sh`, which takes only the closed
  forms of `agent_guest.attach` (UUID, `read`/`write`, an Ed25519 public line) and refuses everything else.

- **A window nobody types into:** a main session started without a prompt waits in `prompt_delivering`; one woken for
  a terminal is `idle` once its agent is ready (`resume_reason` `terminal_wake`, `sessions/journal.py`; change of
  2026-12-04, item 2) and is suspended as an idle one.
  With no open prompt and no terminal attached, the runner
  suspends a waiting one after `SESSION_IDLE_SECONDS` like an idle one
  (`agent_runner.prompts.deliver.SUSPENDABLE`; on a guest with the change `ADR-544`, whose `suspend` takes
  `prompt_delivering` too - an older guest's waiting session is not asked; it holds its VM, which the VM switch then
  counts as active, until a prompt reaches it or it is stopped), so it
  holds no VM share and cost for ever; opening the window again wakes it.
  Nothing is stopped, as E-56 says.
  The VM
  switch still pauses `idle` sessions only.

## Change of 2026-12-04: every session, and the button "tmux starten"

The owner ([E-56](../KONZEPT.md#e-56), change note of 2026-12-04, verbatim there): "Können wir das so machen, dass ich
mit tmux auf jede Claude Code Session zugreifen kann?", the button on a task's sessions ("bei der Session gibt es sowas
wie Tmux starten als Button ... und dann startet das vollautomatisch"), and on the main-session-only rule: "Aber
warum?
Ein Unteragent wird ja auch ganz normal als Claude Code gestartet."
Pull request #643.

1. **Every session of a task can be attached.**
   A subagent runs as an ordinary Claude Code in a pane `s-<session>` of
   its VM's guest, like the main session; nothing in the guest, the helper or the forced command was specific to the
   main session.
   The hub's client end (`agent_hub.terminal.routes.client_side`) and the device's right check
   (`agent_runner.terminal.requests.readable`) no longer refuse a session with `depth > 0`; the rights are its task's,
   unchanged (writers `write`, readers `read`, the per-minute recheck).
2. **A subagent stays while a person is on it.**
   The subagent controller does not suspend an idle subagent while a
   terminal is attached (`Subagents.on_pane_at`, fed from `attached.touched(SUBAGENTS)`; `Turns._suspend` checks again
   under the child's lock), its rest counts from when the last terminal left, and a VM move does not end a child a
   person is connecting to (`Turns.rests`).
   The end of its turn is still handled at once (the parent's
   `subagent.finished` ping), so a parent waiting for its child is never held up by a watching person.
   The prompt
   delivery and the subagent controller each read the attaches since their own last look (`attached.DELIVERY`,
   `attached.SUBAGENTS`), so one never takes an attach away from the other.
   Opening a window on a suspended subagent
   resumes it without an instruction, under the child's lock and the task's resume lock and with the child's limits
   and harness line (`Turns.wake_child`), exactly as its next instruction would - except while the organization's
   credit is used up or a model pause holds it (`billing.pause.deferred`, as `Deliverer.wake_session`).
   A wake that
   must be tried again (`retry`) before its request went to the guest (`Resumer.unsent`: the guest or the store
   cannot be reached now) puts the child back to `suspended` when the runner moved it to `resuming` and no request of
   any attempt went to a guest since (`Resumer.opened`): only a window
   drives a wake, and a child left `resuming` after the window closed would wait for the hub's watchdog to end it (a
   child has no checkpoint); the next window or instruction resumes it as any suspended child.
   A `retry` after the
   request went out keeps `resuming`: the guest may have taken it with only its answer lost, and its agent's ready
   report then makes the child `idle`.
   A wake of a child that was `resuming` already keeps `resuming` too, also when
   its own request never went out, once a request of an earlier attempt went out or the runner restarted since: an earlier
   wake or hand-over may have reached the guest, whose agent would then run under a `suspended` row.
   What stays as before: a request that went out but never reached the guest, after which the
   window closes, is not tried again; the hub's watchdog ends that child once it waited too long in `resuming`.
   A
   main session woken for a window follows the same rule (`Resumer.wake`, which `Deliverer.wake_session` and
   `Turns.wake_child` both call): it too is driven only by the window, and a main session left `resuming` would be
   ended by the same watchdog.
   **Found while building this, for every woken session:** a resumed session never enters the start chain again, so
   the guest's `prompt_delivering` of its resumed agent was no transition and a session woken for a window stayed
   `resuming` - the window waited for a pane it never saw (`terminal.requests.ready` waits for `PANE_STATES`), and the
   hub's watchdog ended the session after 20 minutes in `resuming`.
   Now the wake's `resuming` transition carries the
   reason `terminal_wake`, kept on the runner's row (`runner.session.resume_reason`, runner migration
   `0075_subagent_result_message`), and such a session becomes `idle` when its guest reports the agent ready
   (`sessions.journal`) - also when the window that woke it closed meanwhile: the step `resuming` -> `idle` of a
   resumed agent without a prompt that the state machine already names (`agent_hub.sessions.derive`).
   A resume for a
   prompt or an instruction clears the reason and keeps its former course.
   An idle woken session is suspended again by
   the idle time once nobody is on its pane, a main session by the prompt delivery, a subagent by the subagent
   controller.
3. **A typed turn in a subagent's pane.**
   It is reported `working` with the reason `typed_prompt` when its prompt is no
   instruction of the parent (`runner.subagent_instruction`, or the `subagent.request` of a child from before the
   instructions): `sessions.journal.turn_reason`.
   It is no instruction: it does not count as one, the parent gets no
   ping for it, an instruction of the parent waits until the typed turn ended (`turns.HANDABLE`), and its answer never
   becomes the result of the parent's instruction, decided by the transcript turn every `session.output` names
   (`turn`, the number of user entries with text so far: every prompt, and also an entry such as the summary of a
   compaction inside a turn; a typed prompt starts a later turn), not by the order the guest writes the messages in -
   it writes a turn's last message only once the transcript was quiet or the next prompt arrived, so that message may
   come after `idle` and even after the next prompt's acceptance.
   Every accepted prompt of a child counts its turn
   (`runner.session.prompt_turn`: one above the higher of the turn of its newest message and the turn of the prompt
   before, so a late message never makes it count short); an instruction keeps that turn as its `turn_floor`, and the
   next prompt the child accepts, a typed one too, sets it as the `turn_ceiling` of the instructions accepted before
   it (runner migration `0075_subagent_result_message`, `subagents.session_state`).
   The instruction's result is the
   newest message of a turn at or above its floor and below its ceiling (`results.final`), so the turn number may rise
   inside its turn, read once its end is handled (`Turns._turn_ended`, with the row read again there) and kept as its
   `message_id` (`result_message`; only numbers and IDs, never text), also after a restart of the daemon.
   An
   instruction from before the columns, or one with no message at or above its floor and no ceiling yet, keeps the
   former answer, the child's newest message.
   Once a later prompt bounds an instruction with no message between floor
   and ceiling, its result is the child's newest message when that prompt was accepted (`ceiling_message`; empty when
   the child had none): the guest counts the turns of one agent start only, in the transcript file it reads, so after
   a resume that followed a `/clear` in the pane it counts from 1 again and the numbers lie below the floors; and one
   whose own turn wrote no text has no answer of its own.
   One limit remains: an instruction's last message that the
   guest writes only after a typed prompt was accepted is not taken when the turn number rose inside the instruction's
   turn or the count began again; its result is then its message before it.
   The same holds for such a message that the
   guest reports in the same journal part as the acceptance, because a part writes its outbox items only when it commits
   (`sessions/consume.py`, HOT-40).
   A person who types at once after the end
   does not hold back the parent's `subagent.finished` either: the end of a `working` child's newest instruction that
   was not handled yet is handled at once (`Turns.ended_unhandled`).
   Which operations
   the agent may use in it follows the same rule as a typed turn in the main session: the agent acts as the agent of
   its task ([E-72](../KONZEPT.md#e-72), [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)), so the access
   does not depend on the depth.
   Only the audit differs: a typed turn of a subagent names no person (a child's
   accepted prompt that is no instruction of its parent has no acting user, `credentials.acting.instruction_accepted`),
   while one of the main session names the one writer attached to its pane (ADR-636 point 5).
4. **`window open TASK --session SESSION`** (`agent_platform.window`): the window of that session of the task.
   It
   connects again after a break like the task's window, and closes once that session ended instead of waiting for the
   task's next main session.
   A session that is not the task's is refused (`session_not_in_task`).
5. **The button "tmux starten"** (`web/src/ui/task-tabs/sessions/TmuxButton.tsx`, 06-web.md section 5.3): on the tab
   "Sessions" of a task every session that has not ended has the button below its row - the place where the task's
   sessions are shown.
   It is a link `dfx-agent://open?task=<task>&session=<session>`.
   A browser cannot start a program
   by itself, so `window install` registers a handler for the scheme `dfx-agent` once: the AppleScript applet
   `~/Applications/DFX Agent Link.app` (`osacompile`, then its `Info.plist` gets the identifier `swiss.dfx.agent.link`,
   the scheme and `LSUIElement`, an ad hoc signature again, `lsregister -f`).
   Its only handler is `on open location`,
   which runs `do shell script quoted form of <program> & " window url " & quoted form of theLink`: the link reaches
   the agent tool as one argument and never the shell.
   `window url` takes only the exact form (both IDs UUIDv7, no
   other character, at most 120 characters) and opens a new Terminal window with `window open <task> --session
   <session>`; it asks the hub nothing, the window it opens does.
   When no handler takes the link, the browser keeps
   the focus, and after two seconds the row says in words: run `agent-platform window install` once on the Mac.
   A
   repeated install compares the applet's source kept in its bundle and its `Info.plist`, builds nothing when both are
   current and only registers again; a different app at that place is never replaced (`install_failed`
   `handler_foreign_app`; a failed `osacompile` or `codesign` is `install_failed` `handler_osacompile` or
   `handler_codesign`, the existing code of an install step of the agent tool that did not finish). macOS asks once - on the first click, and again after the handler was rebuilt with a new ad hoc
   signature - whether "DFX Agent Link" may control Terminal; this one consent of macOS is the only step beside the
   install, and the browser may ask once whether it may open the link with the handler.
   When Terminal cannot be
   controlled (`osascript` fails, `terminal_refused`), the applet shows an alert that names the setting
   (System Settings > Privacy & Security > Automation) instead of doing nothing.
   The page cannot see this: after the
   click its focus went to the handler, so it shows no install hint.

### Security reasoning of the change
- **What a link can do:** open a Terminal window that runs `agent-platform window open` for one task and one session,
  nothing else.
  A page that is not agent.dfx.swiss can show such a link as well, and the browser asks before it opens
  an external handler the first time; following it gives the person a window on a session they may read anyway, with
  the rights the hub grants them, and runs nothing they type.
  The applet never passes the link to a shell (`quoted
  form of`), the agent tool refuses every other form before it runs anything (`parse_link`; tested with other schemes,
  hosts, orders, extra parameters, fragments, line breaks, shell characters, encoded and upper-case characters and IDs
  that are no UUIDv7), and the command it starts is built from the two checked IDs with `shlex.join`.
- **Rights:** unchanged and decided by the hub, for a subagent's session as for the main session: its task's
  `task:read` to watch, `task:write` to type, rechecked every minute.
- **What a subagent's pane gives:** the same as the main session's: one pane of Claude Code inside the session's
  sandbox, no shell, the reduced key tables.

### What the change touches elsewhere
[E-56](../KONZEPT.md#e-56) (change note), 03-api.md section 4.10, 05-runner.md section 11.3b, 06-web.md section 5.3,
11-agent-access.md (`window`), 01-requirements.md (E-56), the agent guide.

## Both agent programs
A window opens a session of the first and of the second agent program with the same commands, the same button, the same rights and the same states.
What this decision says of Claude Code holds for the second program too, where this section does not say how it is reached differently.

1. **The program's own terminal client.**
   The guest drives the second program as an app server over its standard input and output, so that process has no screen.
   The program ships a terminal client that shows the conversation of a running app server; the pane `s-<session>`, which every session has from its start, runs that client (`agent_guest.terminal_pane`, `agent_guest.tmux`).
   The app server stays the only process that runs turns, calls the model and holds the thread.
2. **One conversation, one queue.**
   `agent_guest.codex_terminal` stands between the app server's pipes and the guest's protocol: the guest's lines pass unchanged, and what the program says goes to the guest and to the client.
   A text typed in the client starts no turn itself; it enters the guest's own prompt queue and is journaled, bounded and reported like the first program's typed turn (`typed_prompt`).
   Compacting the conversation and beginning a new one (`/compact`, `/new`) go the same way.
   A text typed while a turn runs is kept by the client and sent when the turn ends.
   A prompt of the platform appears in the open client.
   A typed text may be as long as a prompt of the platform (262144 characters); a longer one is refused with that reason before the session takes it.
3. **Started when a person attaches.**
   The client starts when a person attaches, and it starts again only after it ended with an error while somebody is attached.
   A session nobody attached to therefore holds no client.
   After each failure in a row the pause before the next start doubles, from 2 up to 32 seconds, and the pane says when it starts again and that the session goes on.
   When the guest cannot make the client's socket or launch file (a full disk), it tries again after a growing pause while the session goes on.
   A client the person left ends the session, as leaving the first program in its pane does: `agent_start_failed` within the first 10 seconds, `agent_exited` later, with systemd's account of the unit.
   An end of the program itself without a reason of its unit is judged by the same 10 seconds on every program.
   systemd stops the client together with the session's unit and reports that end like a person's leaving, so the guest counts it as one only while the unit and its program still run.
   When the unit itself ended (out of memory, a kill, its runtime limit), the session ends or rests by that reason, as in the first program's pane.
   A restart of the guest's control process ends no session of either program.
   The first program keeps running in its pane; the second one ends with the pipes of the control process, so the restarted process starts it again on the same conversation, in the same state and without a failure.
   A window attached to the second program loses its pane by that and attaches to the new one by itself.
   The new unit gets only the rest of the session's runtime limit, so a restart never extends it.
   A turn that ran is continued: a prompt the program had recorded in its conversation is not run again, one it had not recorded is run again.
   The program records a prompt before its first step on it, so a restart loses no prompt and runs none twice.
   The session's first prompt is kept until it is accepted or refused, and a prompt that runs again keeps the line that names its sender.
   A typed text that is the text of a waiting prompt is accepted as that prompt and keeps its sender as well.
   Where the record cannot be read, the prompt runs again, because a lost instruction would go unnoticed.
   The guest journals the output of a turn and its end together, so a turn whose output is journaled is over and never continued.
   The restarted process leaves alone a session it already started, stopped or reloaded itself.
   Each session goes on by its own: one that cannot be started again ends `agent_exited`, and the others go on.
   A pane or launch file that cannot be removed is tried once more and logged, and the session goes on.
4. **Waiting without a prompt.**
   A main session without a first prompt waits in `prompt_delivering` on both programs, is suspended after the same idle time and woken by the same attach.
   A wake in the same VM continues the conversation the guest recorded last, also when the request names an older one.
   The guest reports a new conversation at once with the session's current state, so a wake in another VM knows it as well.
5. **Which devices.**
   The guest change `SECOND-PROGRAM-TERMINAL` brings the terminal, and the runner feature `program.sessions` says that a runner heeds it.
   The hub places a window of the second program only on a device with that feature and names the change in the device state (`guest_change`).
   The runner starts and resumes such a window only in a VM whose guest holds the change; without one the session fails `combination_unavailable`.
   An attach to a session whose guest lacks the change ends `no_terminal`.
6. **A conversation of any length.**
   An answer to the client is at most 16 MiB.
   When the conversation a client opens is longer, the guest asks the program for it once more without its turns: the terminal opens, says that the earlier conversation is not shown there, and the session still knows it.
   Every other answer past the limit is refused to the client with that reason.
   The guest resumes a conversation without reading its turns back, so its own bound of 4 MiB for a line of the program does not limit the length of a conversation.
7. **A conversation is never replaced without a word.**
   A session that is woken before its first turn starts a new conversation, because the program keeps no file of one without a turn; the guest records that in the session's meta file (`unused_thread`).
   That mark stays until a turn ended or the program's file of the conversation is there; the program's answer to a turn is no evidence, because it comes before the file.
   A conversation that had a turn is always resumed; when its file is missing, the start fails as the first program's does.

### Security reasoning of both programs
- The client runs in a unit of its own (`agent-terminal-<session>`) as the session's user in the session's sandbox, with unix sockets as its only address family: it reaches no network, no gateway and no model.
  It gets no token and no credential.
- It reaches the app server only over the session's socket in `/run/agent-guest/terminal/<session>`, and the guest takes only a client of the session's own account (`SO_PEERCRED`).
- Every method of the client is refused unless the guest names it.
  A forwarded request carries only parameters the guest builds, so a client chooses no other thread, model, permission or directory.
  The program's requests for an approval reach only the guest, which decides them by the session's policy.
- Lines, waiting bytes and clients are bounded; a client that does not read is disconnected and never holds the session up.

## What this changes in earlier decisions
- **[E-51](../KONZEPT.md#e-51) / ADR-484**: the window is no longer a text log with an input line but Claude Code's own
  terminal; `window new` asks for no text; `window log` stays.
  The local session's cleanup of `window install` stays.
  Since the change of 2026-12-04 (item 5), ADR-484 decision 2 no longer holds in one point: `window install` also
  installs and registers the handler of the button "tmux starten" (ADR-484 has the change note).
- **[E-46](../KONZEPT.md#e-46)**: unchanged; its clarification of 2026-12-04 allows the live transmission of terminal
  text that is stored nowhere, so E-56 needs no exception.
  Storing or recording stays forbidden.
- **ADR-106**: its relay and records also carry terminal tunnels.
- **REVIEW.md "Text only (E-46)"** reads "records or stores" since 2026-12-04, so the window needs no exception there;
  `tests/platform/test_text_only.py` stays green (no recorder, no `pipe-pane`; nothing of the person's connection is
  captured or stored by the platform - the existing `capture-pane` of the prompt delivery reads the input box to check
  a delivery and stores nothing).
  Since the section "Files into the window", the window on the person's own computer
  passes the connection through a pseudo terminal of its own and looks at the keys on the way, only for a drag or
  Ctrl+V; it stores and sends none of them, only the file goes through the attachment path.

## Acceptance
- Point: attach, keys, screen, resize, detach, reattach, reader, refusal over the real path
  - How: real `ssh`, the tool's bridge, the hub on uvicorn, the runner's device end, `sshd -i`, tmux, a curses program
  - Test: `tests/platform/hub/stream/test_terminal_e2e.py` (root, Linux)
- Point: latency from a key to its echo
  - How: measured through the same path
  - Test: `test_terminal_e2e.py` writes `terminal-latency.json`
- Point: the hub's rights and pairing, audit without content
  - How: `agent_hub.terminal.routes`
  - Test: `tests/platform/hub/stream/test_terminal_tunnel.py`
- Point: the guest helper
  - How: `agent_guest.attach`
  - Test: `tests/platform/guest/test_attach.py`
- Point: the device end
  - How: `agent_runner.terminal`
  - Test: `tests/platform/runner/terminal/test_requests.py`
- Point: the window and the tool's bridge
  - How: `agent_platform.window`, `agent_platform.terminal`
  - Test: `tests/platform/tool/test_window.py`, `tests/platform/tool/test_terminal.py`
- Point: a session without a first prompt; typed turns; no suspension while attached
  - How: `start`, watchdog, `turn_reason`, `attached`
  - Test: the hub's tasks, failover and sessions suites, the runner's prompts and sessions suites
- Point: change of 2026-12-04: a subagent's pane paired with its task's rights
  - How: `client_side`
  - Test: `test_terminal_tunnel.py` (`test_a_subagents_pane_is_paired_with_the_rights_of_its_task`)
- Point: a subagent attached: not suspended, its turn still ends, woken for a window, not ended by a VM move; typed turns
  - How: `Subagents`, `Turns`, `turn_reason`
  - Test: `tests/platform/runner/subagents/test_turns.py`, `test_vm_release.py`, `tests/platform/runner/prompts/test_terminal.py`
- Point: `window open --session`, `window url`, the handler's install and reinstall
  - How: `agent_platform.window`
  - Test: `tests/platform/tool/test_window.py`
- Point: the button per session with its link, the install hint
  - How: `TmuxButton`
  - Test: `web/tests/ui/tmux-button.test.tsx`, `web/e2e/devices/sessions.spec.ts`
- Point: files into the window: a drag and Ctrl+V found in the keys with real paths and quoting, the rest unchanged
  - How: `windowfiles.Filter`, `ptyrelay.Relay` (a real pseudo terminal)
  - Test: `tests/platform/tool/test_windowfiles.py`
- Point: the upload as attachments and the follow-up, against the hub double (follow-ups only while the root is active, as the hub)
  - How: `windowfiles.Place`, `terminal.attach` with `wg`
  - Test: `tests/platform/tool/test_windowfiles.py`, `tests/platform/tool/fakes/relay.py`
- Point: the device places the files in the workspace, a reader places nothing, no answer is final
  - How: `terminal.files`, `Deliverer.place_files`
  - Test: `tests/platform/runner/terminal/test_requests.py`, `tests/platform/runner/prompts/test_window_files.py`
- Point: a dragged PNG reaches the pane as a VM path and the file there is byte-identical
  - How: real: `ssh`, the window's pseudo terminal and filter, the tool's upload, the hub's attachment and device-request routes, the device end, `AttachmentFetcher`, the guest's file import, `sshd`, tmux; stood in for: the request service's hand-off of the follow-up, the database part of `place_files` and the reading of the answer (each covered by the suites above)
  - Test: `test_terminal_e2e.py::test_a_dragged_png_reaches_the_pane_as_a_path_in_the_vm` (root, Linux)

The end-to-end test needs root, `sshd`, `ssh` and tmux on Linux, so the ordinary CI run skips it.
It was run as root
in an Ubuntu 24.04 container on 2026-12-04: it passed (key to echo: median 15.9 ms, 95th percentile 26.3 ms, the
highest 27.9 ms) once the helper made sshd's privilege separation directory, which it does now; without it every
connection ended before the key exchange.

## Rollout
Hub first (migration `0077_terminal_attach`: the request kind; the routes; `start`; the counting of typed turns and
the watchdog), then the runners (feature `terminal`, the handler, `typed_prompt`) and the next guest golden (the helper,
its sudo rule), then the agent tool (`agent-platform` on the person's Mac; `window install` once more is not needed
for the window, the desktop program keeps calling `window new`; the button of the change of 2026-12-04 needs it, see
below).
An older runner does not announce `terminal`: the window says so and
waits.
Files into the window: the runners first (feature `terminal.files`, the follow-up), then the agent tool; with a
runner that does not announce it, the window passes every key on unchanged, as before.

Change of 2026-12-04 (every session, the button): the hub first (`client_side` without the depth check) and the
runners (`readable` without the depth check, the wake of a suspended subagent, runner migration
`0075_subagent_result_message`), then the web client (the button) and the agent tool (`window open --session`,
`window url`).
For the button, `agent-platform window install` is needed once more on every Mac, also on one that ran
it before: it registers the handler; until then the page names that command after a click.

## Alternatives considered
- **Our own screen stream (pull request #537)**: a terminal renderer and a key protocol of our own - what the owner
  dropped.
- **Opening an SSH port of the VM or the device to the internet**: no new open port; the signed WebSocket at the hub is
  the existing way between a person and a device (ADR-106).
- **One long-lived `sshd` in the VM with a certificate authority**: a listening service and a CA key to keep; `sshd -i`
  per connection needs neither and accepts exactly one key.
- **Running `tmux attach` directly under the runner, without SSH**: the runner would see the screen and the keys in
  clear, and the person's terminal would need a protocol of our own.
- **Asking for a first prompt in `window new`**: the remote-Mac way has none; Claude Code waits for the person.

## Deviation from DESIGN.md
None.
