# ADR-544: The window of a cloud task is a real tmux attach over OpenSSH to the session's pane, relayed through the hub

Status: Accepted (2026-12-03); stacked on the E-52 change of ADR-484 (pull request #505); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)
(2026-12-05): a typed turn acts as the agent of its task, its writer is named in the audit
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): "Files into the window" - with P7 the files are fetched, opened and sealed to the session's guest like the attachments of a prompt, and the runner device carries ciphertext (§4a). The SSH stream of the window stays end to end between the person and the VM. Until then this decision holds as written.

- [KONZEPT](../KONZEPT.md): [E-56](../KONZEPT.md#e-56), [E-51](../KONZEPT.md#e-51), [E-52](../KONZEPT.md#e-52), [E-46](../KONZEPT.md#e-46), [E-49](../KONZEPT.md#e-49), [E-50](../KONZEPT.md#e-50), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: `window new` starts a task whose main session waits without a first prompt, and `window open` puts this terminal into its Claude Code: the person's own `ssh` connects through a loopback bridge of the agent tool, a tunnel of the hub (the VNC relay of ADR-106) and the device to one `sshd -i` started in the session's VM for this connection, whose forced command is `tmux attach` (read-only for a reader) to the session's pane. SSH is the end-to-end encryption; the hub and the device pass on bytes they cannot read and store nothing. The key of a connection is made by the tool for it and goes with it; the hub checks the person's right on the task.

Decision for [E-56](../KONZEPT.md#e-56). (Numbered after its pull request, `adr/README.md`.)

## Context
- The owner used to run Claude Code on a remote Mac with a short script: SSH, `tmux attach`, the real TUI locally,
  everything executed remotely; it worked at once. The window of [E-51](../KONZEPT.md#e-51) (ADR-484) shows a text log
  with an input line; a screen stream of our own was planned (pull request #537). The owner chose the remote-Mac way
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
1. **Transport: SSH inside the existing tunnel.** The agent tool sends the device request `terminal.attach {session,
   window, public_key}` (slot = the window, so windows run side by side and a reconnect replaces its own former
   connection). The device answers `{step: "terminal", key, host_key}`: a fresh tunnel key and the VM's SSH host key
   for these connections (`agent-guest-attach.sh hostkey`), both sealed to the requester. The tool listens on
   `127.0.0.1` only, starts the person's own `ssh` against it and joins that one connection with the hub's WebSocket
   `GET /v1/sessions/{session}/terminal/{request}`; the device joins `GET /v1/device/terminal/{request}` and, once
   paired, starts in the VM `agent-guest-attach.sh sshd SESSION ACCESS KEY` over the VM's `limactl shell` and joins its
   standard input and output with the tunnel. The hub's relay is the one of the VNC tunnels (`agent_hub.vnc.relay`,
   generalized for the pairing text and the audit names); the records are those of `agent_runner.vnc.tunnel`; the
   tool's local end is `agent_platform.vnc.join` (with the starter and the check of the pairing message), with the
   time limits of the VNC viewer; the VNC viewer itself has its own local end, which first takes the one-time password
   (`agent_platform.vnc.bridge`).
2. **The VM side: one `sshd -i` per connection, a forced command.** `agent_guest.attach` writes a private directory
   below `/run/agent-guest/attach` with an `sshd_config` and the one allowed key (`restrict,pty,command=...`) and runs
   `sshd -i`: public key only, only `root` and only with the forced command (`PermitRootLogin forced-commands-only`,
   `ForceCommand`), no forwarding of ports, agents, X11 or tunnels, no user rc, no environment from the client, no PAM,
   nothing listens. The forced command attaches to exactly that session's pane: `tmux -u attach-session -t =s-<id>`,
   for a reader `-r -f read-only,ignore-size` (a reader's keys are not taken and its size does not count) and a line
   that says so. Before it attaches, the server's key tables are reduced to detach, scrolling, selecting and copying
   (`attach.KEY_TABLES`): no command prompt, no new window or pane, no menu, no session chooser, no `run-shell` - a
   client can only type into its pane. The directory goes when the connection ends.
3. **Rights: the hub decides, as for every prompt.** The client end joins only for the request's own user (the person
   or the person's agent: [E-49](../KONZEPT.md#e-49)), the task's main session (never a subagent's, `depth = 0`) that
   runs on the request's device and has not ended, and a person who may read its task (`task:read`, a support release
   included at the hub; the device checks the read right in the verified org log before it wakes the session);
   `write` when the person may write it (`task:write`, a support `write` release included, as for prompts), else
   `read`. Both ends get `{"type":"paired", "session", "access"}`; the device refuses a pairing that names another
   session than its request and starts `sshd` with that access. A person who may not read the task is refused before
   anything is relayed; a device that does not serve the person never gets the request (`device_not_assigned`).
4. **Keys and credentials ([E-50](../KONZEPT.md#e-50)).** The tool makes a fresh Ed25519 key for every connection and
   keeps it in a private temporary directory only while the connection lasts; the VM accepts it only for that one
   `sshd`. The host key lives in the VM (`/var/lib/agent-guest/attach`) and reaches the tool only inside the sealed
   device response, so `ssh` checks the VM end to end (`StrictHostKeyChecking yes`, own known-hosts file). Nothing has
   to be copied to any device; another computer of the person works the same once its agent tool is paired (the open
   deviation of ADR-484 for E-50 is unchanged).
5. **A main session that starts without a prompt.** `POST /v1/tasks` takes `start: true` with only `task.meta`: the
   main session is created and placed as for a prompt and starts Claude Code without an initial prompt (the runner
   already supports that: `prompts.first`), so `window new` asks nothing. Such a session waits in `prompt_delivering`
   for the person; the hub's watchdog leaves a main session in `prompt_delivering` alone while it holds no prompt of
   the queue (`failover.watchdog.at_terminal`): its start is done and it is no stalled delivery; without a terminal
   on it the runner suspends it after the idle time (section "A window nobody types into"). Once a prompt reaches it,
   its delivery counts from the prompt's arrival (`failover.watchdog.delivering_since`).
6. **Typed turns do not consume prompts.** A turn started by typed text is reported `working` with the reason
   `typed_prompt` (`agent_runner.sessions.journal.turn_reason`: an accepted prompt that the runner never delivered), and
   the hub does not count such a turn as a delivered prompt (`agent_hub.sessions.prompts`). Before, the first typed
   turn made the hub take the next prompt a person sent through the platform as delivered, and it never reached the
   session.
7. **The session stays while a person is on it.** The runner does not suspend an idle main session while a terminal
   is attached to it (`agent_runner.terminal.attached`), and its idle time counts from when the last terminal left,
   also for an attach between two of its rounds (`attached.touched`); a session that was suspended meanwhile is woken
   without a prompt when a window opens (`Deliverer.wake_session`), and the window attaches once its pane is there.
8. **Lifetime.** A `terminal.attach` request lives 12 hours (hub `TTL_BY_KIND`, runner `EXPIRY_BY_KIND`); then the
   window connects again by itself, as after sleep or a lost network. `Ctrl-b d` detaches and ends the window; when
   the session's pane ends, the window waits for the task's next session.
9. **The window** (`agent_platform.window`): `window new` (no question; one task ID for every try, looked up after a
   lost answer before it is sent again, as in ADR-484, so a retry never starts a second session; a repeated
   `POST /v1/tasks` with `start` answers only a task that has its main session, else `id_conflict`), `window open` (attach loop, one line while
   Claude Code starts, the situation in words while there is none), `window log` (the text log, unchanged),
   `window install` (no tmux is installed any more: the computer only needs `ssh`). The two panes of ADR-484, the tmux
   server of the windows, `window input` and `window list` are gone. Feature `terminal` of the runner: the window asks
   only a device that announced it and says otherwise that the device runs an older runner.
10. **Files into the window** (changed 2026-12-04, pull request #634; [E-56](../KONZEPT.md#e-56), Nachtrag
    2026-12-04): see the section of that name below.

## Files into the window
The owner dragged a screenshot into the window and Claude Code in the VM answered that it cannot open the Mac path
(`/var/folders/.../Bildschirmfoto ....png`): the path exists only on the Mac, and Cmd+V of an image does nothing
because Claude Code reads the VM's clipboard. Asked whether dragging and pasting images should simply work, the owner
said "ja". Now:

1. **Where the keys are looked at.** For a device that announces `terminal.files`, the window starts `ssh` on a pseudo
   terminal of its own (`agent_platform.ptyrelay`: raw mode once `ssh` put its pseudo terminal into raw mode, so Ctrl-C
   interrupts a connection that is still being set up as before; resize; the window's own lines on the last row) and
   passes the person's keys through `agent_platform.windowfiles.Filter` before they go to `ssh`. A drag in macOS
   Terminal types the files' paths, shell-escaped or quoted, followed by a space, inside the bracketed-paste markers
   (Claude Code asks for them, tmux passes that on) or as one read of plain text. A paste whose whole text is one or
   more absolute paths of regular files on this computer is a drag; anything else goes on unchanged, also a path that
   does not exist, a directory, text around a path, a path typed key by key and the first plain read after the window
   waited for an upload or the clipboard (the keys typed meanwhile arrive in it together). For another device nothing changes:
   `ssh` runs on the terminal itself.
2. **Pasting an image: Ctrl+V.** Cmd+V of an image types nothing in Terminal, so nothing of it reaches the window.
   Claude Code's own key for pasting an image is Ctrl+V; it reaches the window as the byte 0x16. With an image on the
   Mac's clipboard (`osascript`, `the clipboard as «class PNGf»`) the window writes it to a private temporary file
   (`clipboard-<time>.png`, removed after the upload) and handles it like a dragged file; without one the 0x16 goes on
   unchanged.
3. **The way to the VM: a follow-up of the window's own request.** Of the two ways - the attachment delivered into the
   workspace, or a new device request - the simplest that keeps the rights and the sealing is the first one on the
   request that is already open: the files are sealed under the workgroup key and uploaded as prompt attachments
   (`agent_platform.attachments`, ADR-109: the hub sees ciphertext, checks `task:write` as for `task prompt --file`,
   and the same limits apply: at most 10 files, none empty or above 32 MiB), then named in a follow-up
   `{session, files}` of the connection's `terminal.attach` request (sealed to the device, signed by the person). No
   request kind, no hub route and no migration is added; the hub accepts a follow-up only while the root is active. The
   device answers it for a connection with `write` access only: `Deliverer.place_files` fetches, checks and opens the
   files like the files of a prompt and imports them into `attachments/window-<follow-up id>/` of the workspace (the
   guest's `files/import`); the answer `{step: "files", paths}` names their paths in the session's sandbox. A reader's
   follow-up is `failed forbidden`. No answer to a follow-up is `final`: the hub ends the whole chain on a final
   response, and the connection with it.
4. **The pane** gets those paths instead of the Mac paths as one bracketed paste, so Claude Code takes an image as an
   image and another file by its path. While the upload runs, the window says so on the last row; a refusal (too many,
   too large, unreadable, a reader's window, no answer within 120 s, a temporary file this computer cannot write) is
   one plain line there, cut to the terminal's width and starting with "Nothing was put into the session.", in the
   words of the window's other failures (`window.problem`, `errors`), and nothing is typed. Keys typed meanwhile wait
   and follow in their order; should the filter fail unexpectedly, the keys go on as typed.
5. **Unrecorded (E-46).** Only the files go through the attachment path. The terminal's bytes are passed on, looked at
   only on the person's computer for a drag or Ctrl+V, and stored or sent nowhere else; the device logs the number of
   files placed, never a name or content.

## Security reasoning
- **Who can connect:** only somebody whose request the hub stored (signed by the person or the person's agent, for a
  device that serves the person) and who then joins the tunnel with the same identity and a right on the session's
  task. The device trusts the hub's access decision as it trusts its queue of prompts: the hub is the authority on
  rights (03-api.md section 3); a hub that lied could only grant what a prompt of that person could do as well.
- **What a connection can do:** type into one pane of Claude Code, which runs inside the session's sandbox under the
  platform harness and hooks ([§10](../KONZEPT.md#k-10) unchanged); a typed turn acts as the agent of its task like
  every turn and names the attached writer in the audit (changed 2026-12-05 by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md), [E-65](../KONZEPT.md#e-65)). It gets no shell in the VM, no port or agent forwarding and no other session: `ForceCommand` and the key
  option `command=` fix the program, `restrict` removes every forwarding, the reduced key tables remove tmux's command
  prompt, menus and windows. A reader's client is read-only in tmux itself.
- **What the platform sees:** the hub and the runner pass on SSH's ciphertext inside the tunnel's AES-GCM records
  (ADR-106: numbered, so a dropped, repeated or reordered record ends the tunnel). They log that a connection existed,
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
  a running ssh service of the VM would otherwise make; the helper makes it (`attach.PRIVSEP_DIR`). The VM's host key
  is made under a temporary name and linked into place, so two first connections at once never overwrite each other's
  key. A tmux client that fails while the pane is still there ends with `FAILED`, so the window connects again instead
  of taking it for a detach.
- **A mode left behind:** a person who scrolled leaves the pane in tmux's copy mode, where keys go to the mode; the
  guest ends any mode before it types a prompt or an interrupt (`agent_guest.delivery.TmuxPane.leave_mode`).
- **Keys:** a connection's private key exists only on the person's computer for the time of the connection; a stolen
  one is worthless afterwards (its `sshd` is gone). The host key never leaves the VM unsealed.
- **Files into the window:** a file reaches the session only after the person's own drag or Ctrl+V; the upload needs
  `task:write` at the hub and the placement a `write` connection at the device, so a reader places nothing. The file
  travels sealed under the workgroup key (as a prompt's), the device opens it with the key of the session's workgroup
  (a file of another workgroup does not open) and imports it with the guest's import rules into the session's own
  workspace. The paths typed into the pane hold no space, quote or control character (checked by the window).
- **The Lima user's new sudo rule** allows exactly `/usr/local/sbin/agent-guest-attach.sh`, which takes only the closed
  forms of `agent_guest.attach` (UUID, `read`/`write`, an Ed25519 public line) and refuses everything else.

- **A window nobody types into:** a main session started (or woken) without a prompt waits in `prompt_delivering`;
  with no open prompt and no terminal attached, the runner suspends it after `SESSION_IDLE_SECONDS` like an idle one
  (`agent_runner.prompts.deliver.SUSPENDABLE`; on a guest with the change `ADR-544`, whose `suspend` takes
  `prompt_delivering` too - an older guest's waiting session is not asked; it holds its VM, which the VM switch then
  counts as active, until a prompt reaches it or it is stopped), so it
  holds no VM share and cost for ever; opening the window again wakes it. Nothing is stopped, as E-56 says. The VM
  switch still pauses `idle` sessions only.

## What this changes in earlier decisions
- **[E-51](../KONZEPT.md#e-51) / ADR-484**: the window is no longer a text log with an input line but Claude Code's own
  terminal; `window new` asks for no text; `window log` stays. The local session's cleanup of `window install` stays.
- **[E-46](../KONZEPT.md#e-46)**: unchanged; its clarification of 2026-12-04 allows the live transmission of terminal
  text that is stored nowhere, so E-56 needs no exception. Storing or recording stays forbidden.
- **ADR-106**: its relay and records also carry terminal tunnels.
- **REVIEW.md "Text only (E-46)"** reads "records or stores" since 2026-12-04, so the window needs no exception there;
  `tests/platform/test_text_only.py` stays green (no recorder, no `pipe-pane`; nothing of the person's connection is
  captured or stored by the platform - the existing `capture-pane` of the prompt delivery reads the input box to check
  a delivery and stores nothing). Since the section "Files into the window", the window on the person's own computer
  passes the connection through a pseudo terminal of its own and looks at the keys on the way, only for a drag or
  Ctrl+V; it stores and sends none of them, only the file goes through the attachment path.

## Acceptance
| Point | How | Test |
|---|---|---|
| attach, keys, screen, resize, detach, reattach, reader, refusal over the real path | real `ssh`, the tool's bridge, the hub on uvicorn, the runner's device end, `sshd -i`, tmux, a curses program | `tests/platform/hub/stream/test_terminal_e2e.py` (root, Linux) |
| latency from a key to its echo | measured through the same path | `test_terminal_e2e.py` writes `terminal-latency.json` |
| the hub's rights and pairing, audit without content | `agent_hub.terminal.routes` | `tests/platform/hub/stream/test_terminal_tunnel.py` |
| the guest helper | `agent_guest.attach` | `tests/platform/guest/test_attach.py` |
| the device end | `agent_runner.terminal` | `tests/platform/runner/terminal/test_requests.py` |
| the window and the tool's bridge | `agent_platform.window`, `agent_platform.terminal` | `tests/platform/tool/test_window.py`, `tests/platform/tool/test_terminal.py` |
| a session without a first prompt; typed turns; no suspension while attached | `start`, watchdog, `turn_reason`, `attached` | the hub's tasks, failover and sessions suites, the runner's prompts and sessions suites |
| files into the window: a drag and Ctrl+V found in the keys with real paths and quoting, the rest unchanged | `windowfiles.Filter`, `ptyrelay.Relay` (a real pseudo terminal) | `tests/platform/tool/test_windowfiles.py` |
| the upload as attachments and the follow-up, against the hub double (follow-ups only while the root is active, as the hub) | `windowfiles.Place`, `terminal.attach` with `wg` | `tests/platform/tool/test_windowfiles.py`, `tests/platform/tool/fakes/relay.py` |
| the device places the files in the workspace, a reader places nothing, no answer is final | `terminal.files`, `Deliverer.place_files` | `tests/platform/runner/terminal/test_requests.py`, `tests/platform/runner/prompts/test_window_files.py` |
| a dragged PNG reaches the pane as a VM path and the file there is byte-identical | real: `ssh`, the window's pseudo terminal and filter, the tool's upload, the hub's attachment and device-request routes, the device end, `AttachmentFetcher`, the guest's file import, `sshd`, tmux; stood in for: the request service's hand-off of the follow-up, the database part of `place_files` and the reading of the answer (each covered by the suites above) | `test_terminal_e2e.py::test_a_dragged_png_reaches_the_pane_as_a_path_in_the_vm` (root, Linux) |

The end-to-end test needs root, `sshd`, `ssh` and tmux on Linux, so the ordinary CI run skips it. It was run as root
in an Ubuntu 24.04 container on 2026-12-04: it passed (key to echo: median 15.9 ms, 95th percentile 26.3 ms, the
highest 27.9 ms) once the helper made sshd's privilege separation directory, which it does now; without it every
connection ended before the key exchange.

## Rollout
Hub first (migration `0077_terminal_attach`: the request kind; the routes; `start`; the counting of typed turns and
the watchdog), then the runners (feature `terminal`, the handler, `typed_prompt`) and the next guest golden (the helper,
its sudo rule), then the agent tool (`agent-platform` on the person's Mac; `window install` once more is not needed,
the desktop program keeps calling `window new`). An older runner does not announce `terminal`: the window says so and
waits. Files into the window: the runners first (feature `terminal.files`, the follow-up), then the agent tool; with a
runner that does not announce it, the window passes every key on unchanged, as before.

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
