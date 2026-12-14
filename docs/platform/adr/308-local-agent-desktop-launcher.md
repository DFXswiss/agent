# ADR-308: Local agent from a desktop icon, one tmux session operated locally and in the browser

Status: **Superseded by [ADR-484](484-cloud-task-window.md)** (2026-12-02; the owner on the icon "DFX Agent": "das kann
weg"): the local session is removed and the cloud task window of [E-51](../KONZEPT.md#e-51) takes its place; ADR-484
section "The local session is removed" names what went and what an existing installation does.
Before: Accepted
(2026-11-30); revised 2026-12-01 for [E-46](../KONZEPT.md#e-46) (text only); **revised 2026-12-01 (second revision): a
local session needs no execution device** – the user's computer is no device of the organization, runs no runner, no
service as root, builds no image and keeps no VM.
The text below is the decision as it was.
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): its "no keystroke path" (§6 Punkt 7 for local sessions) is no rule any more; the ADR is superseded anyway.

- [KONZEPT](../KONZEPT.md): [E-47](../KONZEPT.md#e-47), [E-46](../KONZEPT.md#e-46), [§6 Punkt 7](../KONZEPT.md#k-6-b7), [§3 Punkt 5](../KONZEPT.md#k-3-b5), [§10](../KONZEPT.md#k-10), [Idee 35](../KONZEPT.md#k-idee-35)
- Deviates from DESIGN.md: no
- Summary: Local agent from a desktop icon: `agent-platform local install` puts `DFX Agent.command` on the desktop; each double click creates a task with a local main session and a new tmux session running the user's Claude Code, opens Terminal and attaches.
  A small bridge process of the agent tool, running as the user only while local sessions run, sends Claude Code's transcript as text (`session.output`, `session.tool`; never `session.terminal`, E-46), signed by the user's own paired agent (ADR-082), and writes the starter's signed text messages (`session.input`) into the session with Enter.
  No execution device, no runner, no image, no VM.

Decision for [E-47](../KONZEPT.md#e-47) (packages LCL-01 and LCL-02), within [E-46](../KONZEPT.md#e-46): on
agent.dfx.swiss a local session is text – its text log and a text input –, never a terminal recording or a keystroke
path, so [§6 Punkt 7](../KONZEPT.md#k-6-b7) holds for local sessions as well.
It adds a session that runs on the
user's own computer outside a Lima VM next to [§3 Punkt 5](../KONZEPT.md#k-3-b5), and it is not a platform session in
the sense of [§10](../KONZEPT.md#k-10): following [A3](../KONZEPT.md#a-3) the execution ban covers platform sessions,
not the user's computer.
Sessions in platform VMs keep §6 Punkt 7 and §10 unchanged.
(Numbered after its pull request,
`adr/README.md`.)

## Why the second revision
The first two versions required the Mac to be an execution device of the organization (ADR-074, decision 1): the
desktop icon ran `device add --this-computer`, which installed the runner as a LaunchDaemon, built a golden image and
kept a warm VM.
On the first real setup the owner's MacBook Air then showed on the organization's devices page as
"Eigenes Gerät · 1 von 3 VM-Plätzen belegt".
The owner, 2026-12-01:

> „MacBook Air M5 gehört sofort entfernt, das hat hier nichts verloren“

and, on what the icon was always meant to be: a symbol on the desktop that starts Claude Code in a tmux session on the
own computer and makes the session visible and operable on agent.dfx.swiss – nothing more.
The device was removed
(`device remove --this-computer`).
This revision drops the device from the local session entirely.

## Context
- The client wants an icon on the macOS desktop: every double click starts Claude Code in a new, independent tmux
  session on the local computer, opens the local terminal and registers the session at agent.dfx.swiss, where it is
  visible and can be watched **and operated**; both surfaces work on the same tmux session.
  Closing the terminal window
  leaves Claude Code running, sessions can be reopened, several run in parallel; choosing an existing session at start
  is not part of V1.
- [E-46](../KONZEPT.md#e-46): the platform stores and transfers text only; Claude Code is logged as text (prompts,
  output, tool calls - since 2026-12-12 only their facts, no result text).
- The person's computer must not appear in the organization's device list, offer VM slots, build an image, keep a VM
  or run a service as root (the owner's rule above).
- Only a device may author the `session.*` records of a session ([04-crypto.md](../spec/04-crypto.md) §4.3) – the rule
  that made the device necessary.
  But the agent tool already acts with a principal of its own in every organization of
  its user: the **paired agent** ([ADR-082](082-agent-own-identity.md)), added to the org log with `agent_add`, certified
  under the user's key (L5), with exactly the rights of its user (`acting`) and no role, access or assignment of its
  own.
  It is listed only among the person's own agents, never on the devices page.
  It signs `task.meta` of a local
  session today, and since #377 the platform treats a user's own agent as that user wherever a signed author meets a
  person ("an agent is never more and never less than its user", [11-agent-access.md](../spec/11-agent-access.md) §6)
  – the `session.input` of a local session already accepts it (#363).
- Claude Code on macOS keeps its login in the user's login keychain; a process started from the user's terminal
  reaches it, a LaunchDaemon does not.

## Decision
1. **Where it runs.**
   A local session runs Claude Code directly on the user's computer, as the user, in a tmux session
   of a private tmux server of that account – no Lima VM, no sandbox, no platform harness, no hooks, no model gateway,
   no runner.
   It uses the user's own Claude Code and its own login (the `claude` on the user's `PATH`).
   Billing: own
   hardware and own model access, no DFX charge ([Idee 45](../KONZEPT.md#k-idee-45)); local sessions take no VM slot
   and no capacity of any device.
   **The computer is no execution device**: it is not enrolled, not listed on the
   devices page, offers no VM slots, builds no image, keeps no VM, and nothing runs as root.
2. **Who signs.**
   The `session.*` records of a local session are authored by the **paired agent of its starter** (the
   agent tool on that computer, ADR-082) – the principal that already exists for the person, visible only among the
   person's agents.
   Rule change in [04-crypto.md](../spec/04-crypto.md) §4.3, kinds `session.output`, `session.tool`,
   `session.status`: author *device* (assigned to the workgroup, the session runs on this device) **or**, for a session
   with `local_session`, a *user or agent* with `acting(author) == triggered_by` of the session and wg write at `lh`.
   The hub refuses every other author; readers apply the same rule with the session's `local_session` and
   `triggered_by` from the hub, the same trust they give today to the hub's binding of a session to its device.
   No new
   principal, no device row, nothing in the organization's device list.
3. **The desktop icon.**
   `agent-platform local install [--org ORG] [--wg WG]` writes `~/Desktop/DFX Agent.command`
   (0755), a short shell script that runs `agent-platform local start --attach --wg <wg>` by its absolute path; macOS
   opens it in a new Terminal window.
   The workgroup is chosen once at the install: `--wg`, else the default workgroup of
   `--org`, else the default workgroup of the only organization of the account; with several, a numbered list in the
   terminal, else `org_ambiguous` naming them (`orgs`).
   Without tmux it runs `brew install tmux` (no Homebrew:
   `tmux_missing`).
   **It sets up nothing else**: no `device add`, no LaunchAgent, no LaunchDaemon, no file outside the
   icon.
   Removing the icon leaves nothing of the platform on the computer (tmux stays a Homebrew package of the user;
   `brew uninstall tmux` removes it).
4. **A double click** (`agent-platform local start [--wg WG] [--attach]`) always creates a new task and session:
   1. `POST /v1/tasks` with only the sealed `task.meta` (title `Local session <local time>`) and `local_session: true`,
      no placement; the hub answers task and main session (`requested`, no device);
   2. one tmux call on the private socket creates the detached session `s-<session_id>` running
      `claude --session-id <session_id>` in the current directory and sets the session options `@dfx_task`, `@dfx_user`
      and the status line (`status-right`: `agent.dfx.swiss: connecting ...`);
   3. it makes sure the **bridge** runs (item 6) and waits until the bridge reports the session `working` (at most
      10 s); otherwise the terminal says so before it attaches;
   4. with `--attach` the process becomes `tmux attach-session` to it.
      Closing the Terminal window only ends this
      client; the tmux server, Claude Code and the bridge keep running.
5. **The private tmux server.**
   Socket `/tmp/dfx-agent-<uid>/tmux` in a directory of mode 0700 owned by the account
   (refused when it is a link, owned by anybody else or open to others); the tmux binary is the first of the Homebrew
   and system paths that exists.
   Targets: `=<name>` only for `has-session`, `kill-session`, `attach-session`; every
   command that takes a pane or window (`show-options`, `set-option`, `show-environment`, `display-message`,
   `paste-buffer`, `send-keys`) takes `=<name>:` (tmux 3.7b refuses `show-options -t =<name>`; tested against a real
   tmux).
   Module `agent_platform/localhost.py` (moved from the runner).
6. **The bridge** (`agent-platform local bridge`, module `agent_platform/localbridge.py`): one process per account, as
   the user, started detached by `local start` and `local open` when it does not run (lock
   `/tmp/dfx-agent-<uid>/bridge.lock`), with the agent tool's own sign-in.
   It **ends by itself** 60 s after the last
   `s-*` tmux session of the private server is gone, and the tmux server ends with its last session – so nothing runs
   while no local session runs, and a restart of the computer leaves nothing running.
   Its state lives next to the
   socket, `/tmp/dfx-agent-<uid>/<session>/transcript-keys` (0600), and goes with the reboot.
   It
   - **adopts** every session `s-<id>` whose `@dfx_user` is the signed-in user and reports it `working`
     (`POST /v1/sessions/{session}/local {state}`, item 7); one that does not take within 60 s fails with
     `agent_start_failed` and `details {local: "not_adopted", cause}` – in the task and in the tmux session's status
     line (`agent.dfx.swiss: NOT connected (<cause>) ...`), never silently;
   - follows Claude Code's transcript `<config dir>/projects/<cwd key>/<session_id>.jsonl` through the guest's
     `LineReader` and `TranscriptParser` (no symlinks, a regular file of the user; one read of at most 8 MiB per poll,
     the guest's `QUIET_SECONDS`), seals the records as `session.output` and `session.tool` under the workgroup key the
     agent holds and posts them (`POST /v1/events`); a lock per session serialises the poll and the end of the
     session; only a session that really ended (its tmux session is gone or stopped) closes an open tool call as
     `interrupted` – a bridge that only restarts leaves it open;
   - pulls the session's `session.input` events with the agent tool's event reads, verifies them (E1–E5, author =
     the signed-in user or one of its agents, signed time at most 60 s from the clock, event ID not handled before,
     text without control characters but line break and tab) and writes the text as one bracketed paste followed by
     Enter; everything else is dropped with a line in the bridge log;
   - sends a heartbeat every 30 s (`POST /v1/sessions/{session}/local`); its answer carries a pending control:
     `interrupt` presses Escape, `stop` ends the tmux session; a tmux session that ended is reported `stopped`.
     The bridge never creates a tmux session (B2: a hostile hub cannot start anything on the computer) and never reads
     the screen (no `pipe-pane`, no `capture-pane`, no `session.terminal`).
7. **Hub.**
   - `POST /v1/tasks` with `local_session: true` needs exactly the `task.meta` event and **no placement**
     (`400 request_invalid`, pointer `/local`); the caller needs wg write.
     The main session is created `requested`
     with `local_session = true`, **no device**, `triggered_by` the caller (for an agent: its user); audit
     `task.create` with `local: true`.
     No scheduler, no `session.start` hint, no device state.
   - `POST /v1/sessions/{session}/local {state, reason?}` (`task:write`; the `details` of a session that did not take
     go with its `session.status` event), only by the session's
     `triggered_by` or an agent of it and only for a local session: the transitions `requested → working`,
     `working → stopped`, `requested → failed`, and the heartbeat (same state).
     The answer names the pending control
     (`interrupt`, `stop` or none).
     A local session without a heartbeat for 10 minutes ends `failed` with reason
     `local_unreachable` (the computer slept or was switched off; the tmux session may still be there and is shown as
     such by `local list`).
   - Event kinds: `session.output`, `session.tool`, `session.status` of a local session from its starter or the
     starter's agent (decision 2); `session.input` (author user or agent, `task` and `session` set, body `{text}`,
     1–4096 characters, no control characters but line break and tab) only by `triggered_by` or that person's
     own-identity agent (as since #363; the tool's `local input` sends it), while the session is live
     (`409 session_ended`, `403 input_forbidden`).
     The hub never sees a text in plaintext (ADR-003).
   - `POST /v1/sessions/{session}/control` for a local session stores the control for the next heartbeat answer.
   - A prompt to a task whose local main session has not ended is refused (`409 session_local`).
   - Migration: local sessions of the first version that are still live (placed on a device) end `stopped`; the
     device-state section `local_sessions` and its runner area `agent_runner/localsessions/` are removed.
8. **Web.**
   A local session has no terminal view (E-46): the Claude Code tab shows a line that leads to the chat and,
   for the starter, names the reopen command.
   The chat tab is the session's text log; the starter of a live local
   session writes text messages in the composer, every other reader reads.
   A failed local session that was not taken
   over says so in its own text ("not taken over", with the cause).
   No device is shown for a local session.

## What stays different from a platform session
- The text log holds Claude Code's output and tool calls and the messages written in the browser; what the user types
  directly in the local terminal is not shown as its own item (Claude Code's answer to it is).
- After `/clear` Claude Code continues in a new transcript file; V1 follows the file of the session ID only.
- No platform tools inside the session (it is the user's own Claude Code; the agent tool works there as everywhere).
- No context checkpoint, no resume elsewhere, no idle suspend; the session lives as long as its tmux session, and is
  visible on agent.dfx.swiss while the computer is awake (the bridge needs the network).
- Messages written in the browser are sealed events like prompts: every reader of the workgroup reads them.

## Plan
1. **This pull request:** this revision only, so the owner sees the construction before code is written.
2. **Code (one draft pull request after the owner agreed):**
   - agent tool: `local install` without `device add` and with `--org`/`--wg`; `local start` without placement;
     `local bridge`; `localhost.py` (the tmux module, `=<name>:` targets); `localbridge.py` (adoption, transcript,
     input, heartbeat, control, status line).
     The review findings of #353 on `localsessions/` carry over to the
     bridge: one bounded read per poll, the guest's `QUIET_SECONDS`, `interrupted` only when a session ended, one
     lock per session, no control characters in a text message.
   - hub: the `local_session` task without placement, the route `.../local`, the author rule of decision 2 for local
     sessions, the heartbeat timeout, the control for the heartbeat, the migration that ends the old live local
     sessions; the removal of the device-state section and of `require_own_device`.
   - runner: remove `agent_runner/localsessions/`.
   - contracts: `tasks-create.request` (`local_session` without placement), `session-local.{request,response}`,
     author tables, `session.input` text pattern, failure reason `local_unreachable`; change note.
   - tests: the bridge against a real tmux (system tmux and a build of 3.7b), the hub's author rule and transitions,
     the web text.
3. **Fixes of own devices that stay valid without local sessions** (same code pull request, separate commits):
   `device add --this-computer` writes `hub.device_enrollment` for org enrollments, with a migration for the devices
   enrolled before; the runner's store is never stopped by a command beside the daemon and comes back by itself when
   it is gone; an own device builds its golden and keeps a pool VM only when a VM session needs one (rule of HOT-50,
   agreed with #364); the guest's `set-option -t =<name>:`.

## Consequences
- The computer of a person who only uses local sessions carries no platform service and no platform data beyond the
  agent tool's own sign-in and the files in `/tmp/dfx-agent-<uid>/`.
- One more author rule in 04-crypto.md §4.3: the starter's agent writes the text log of its local sessions.
  A
  workgroup reader can tell such a log from a device's by its author.
- Contracts, hub migration and specification ([03-api.md](../spec/03-api.md), [04-crypto.md](../spec/04-crypto.md),
  [05-runner.md](../spec/05-runner.md) §18 removed, [06-web.md](../spec/06-web.md) §5.2a,
  [11-agent-access.md](../spec/11-agent-access.md)) change with the code pull request.

## Alternatives considered
- **The computer as an execution device (the first two versions):** puts a runner, an image and a VM on a computer
  whose owner wanted an icon, and shows it on the organization's devices page – refused by the owner.
- **A device of its own, hidden from the devices page** (a new device kind "personal"): a second device model with
  enrollment, keys, assignment and a filter in every device list, for something the paired agent already is.
- **A LaunchAgent of the user for the bridge:** survives without a local session and stays installed after the icon is
  removed; the bridge started by `local start` ends with the last session.
- **The bridge inside the tmux server** (a hidden tmux session): it would show in tmux and end with `kill-server`, but
  `local list` and the user's own tmux habits would see it; a detached process with a lock is invisible and ends by
  itself.
- **The browser types into the session through the hub without the bridge:** there is no path from the hub to the
  computer without a process there; the bridge is that process, and only while sessions run.
- **Recording the tmux pane or reading the screen (`capture-pane`)**: forbidden by E-46.
- **Anyone with workgroup write may write:** a message to a local session runs commands on somebody's own computer
  with their rights; only its starter may.

## Deviation from DESIGN.md
None.
