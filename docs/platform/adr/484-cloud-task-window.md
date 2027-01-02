# ADR-484: A desktop program starts a normal cloud task, operated from a local tmux window

Status: Accepted (2026-12-02); the `via_agent` mark of a window prompt below is for the owner to confirm with the
merge (the change of [§6 Punkt 7](../KONZEPT.md#k-6-b7) is decided: changed 2026-12-02 by [E-52](../KONZEPT.md#e-52), section
"Typing into a session's terminal is allowed"); amended 2026-12-02: **the local session of
[E-47](../KONZEPT.md#e-47) is removed** and this program takes its place (section "The local session is removed");
[ADR-308](308-local-agent-desktop-launcher.md) is superseded
Changed 2026-12-03: the text log names every author by the name the web app shows (decision 5), never an agent's
ID; the first use showed `member 01a23687` above the first prompt, the ID of the paired agent.
The agent tool's and
the web app's readers of names now take a `member.profile` as the own name of the person its `ref` names, as
ADR-082 defines the self rule (`ref == acting(author)`) and ADR-073 rank 1 now says: an agent with its own identity
writes its person's name; before, the agent tool filed it under the agent and the web app dropped it.
Changed 2026-12-03 by [E-56](../KONZEPT.md#e-56) ([ADR-544](544-window-ssh-tmux-attach.md)): the window is a real
`tmux attach` over SSH to the main session's pane; the question for a text (decision 3), the two panes of the window
and its prompt line (decisions 4 and 6), `window input` and `window list` are replaced by it; the text log (decision
5) stays as `window log`, the removal of the local session stays.

- [KONZEPT](../KONZEPT.md): [E-51](../KONZEPT.md#e-51), [E-43](../KONZEPT.md#e-43), [E-49](../KONZEPT.md#e-49), [E-46](../KONZEPT.md#e-46), [E-47](../KONZEPT.md#e-47), [E-32](../KONZEPT.md#e-32), [E-50](../KONZEPT.md#e-50), [§6 Punkt 6](../KONZEPT.md#k-6-b6), [§6 Punkt 7](../KONZEPT.md#k-6-b7), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: `agent-platform window install` puts the program "DFX Cloud Task" on the desktop; a double click asks for a text, creates an ordinary platform task with it (`task create`:
  the text is the task and its first prompt) and opens a tmux window on the person's computer whose upper pane prints the task's text log from its beginning and live and whose lower pane sends each line as a prompt (`task prompt`).
  The task runs on the platform like every other; the computer runs only the window, and only while it is open.
  The local session of E-47 (ADR-308) is removed: `window install` ends what of it is left on the computer, and the hub ends its live sessions (migration `0076_local_sessions_removed`).

Decision for [E-51](../KONZEPT.md#e-51) (package CLD-01).
(Numbered after its pull request, `adr/README.md`.)

## Context
- The owner, 2026-12-02: a program on the desktop, a text that is both the task and the first prompt, everything in the
  cloud, locally only a tmux window to read and prompt; the session goes on when the MacBook is down; every other rule
  as for a normally created task.
  Before: "ich will meinen mac freihalten [...] aber eben genau nicht auf meinem gerät".
- The local session of [E-47](../KONZEPT.md#e-47) ([ADR-308](308-local-agent-desktop-launcher.md)) is the opposite:
  the person's own Claude Code works on the person's computer, which is what the owner's words above exclude ("genau
  nicht auf meinem gerät").
- Everything the window needs exists already in the agent tool, with the same hub routes, permissions and checks as the
  web client ([agent-parity.md](../agent-parity.md), rows `task-create`, `task-prompt`, `session-follow`):
  `tasks.task_create` (`POST /v1/tasks` with the sealed `task.meta` and `prompt`), `tasks.task_prompt`
  (`POST /v1/tasks/{task}/prompts`, the composer's route and the hub's queue of waiting instructions),
  `tasks.task_follow` (the task's text log, E-46) and `tasks.task_answer` / `diagnose.task_next` (state, reason and
  next step).
  The private tmux directory of the local sessions (`localhost`, 0700) and the choice of the workgroup and
  the desktop file of `local install` (`local.choose_workgroup`, `local.Local`) existed as well; with the removal of the
  local session they moved into `agent_platform.window` (`Local`, `choose_workgroup`).

## Decision
1. **The task is a normal task.**
   `window new` calls `tasks.task_create` with the person's text and nothing else (no
   placement, no mode, no flag): the hub creates and places it as for the browser or `task create`; it runs in a work
   VM with the platform harness, hooks, model gateway, subscriptions, billing, GitHub operations, checkpoints, working
   modes (none on by itself), end and close.
   The hub cannot tell the task from one created with `task create` (both
   come from the agent tool), and a prompt from the window is the same `prompt` event on the same route as one from
   the browser: signed by the person's agent tool on this computer (as itself when the agent has its own identity, else
   with the person's identity), queued by the same queue, and marked `via_agent` by the hub as every prompt of
   the person's agent tool (see "What this changes").
   There is no other path into the session.
2. **The program.**
   `window install [--org] [--wg]` writes `~/Desktop/DFX Cloud Task.command` (0755), which runs
   `agent-platform window new --wg <wg>` by its absolute path; the workgroup is chosen once (`--wg`, else the default
   workgroup of `--org` or of the only organization, else a numbered list in a terminal).
   Without tmux it runs
   `brew install tmux`.
   Nothing else is installed: no device, no LaunchAgent, no service.
   It ends what the removed
   local session left on the computer (section "The local session is removed").
   **Changed 2026-12-04 by [ADR-544](544-window-ssh-tmux-attach.md)** (section "Change of 2026-12-04", item 5):
   `window install` also installs the handler of the button "tmux starten", the applet
   `~/Applications/DFX Agent Link.app`, and registers it for the scheme `dfx-agent`.
   It still installs no device, no
   LaunchAgent and no service: the applet runs only when a link of the button is opened.
3. **The text.**
   `window new` asks in the terminal ("What should the new task on agent.dfx.swiss do?"); Enter sends, a
   line ending in `\` goes on in the next line (as in Claude Code), and the lines of a paste, which arrive in one burst
   (the next line is there within 50 ms), stay one text; the terminal's line editor (`readline`, where Python has it)
   takes lines longer than the terminal's own line limit.
   The text is sent once.
   The task ID is made before
   the request: after a lost answer (`hub_unreachable`) Enter looks the task up under that ID; found, the task is
   there and its window opens; only an answer `not_found` sends it again, and any other answer is said and asked
   again.
   So it is never created twice: the hub answers a known task ID only for byte-identical events, which a second
   sealing does not give (`id_conflict`).
4. **The window.**
   A tmux session `w-<task_id>` on its own server `/tmp/dfx-agent-<uid>/window` (a 0700 directory of
   the account; the removed local sessions had their own server `tmux` in it), two panes running the agent tool as the person:
   `window log <task>` above and `window input <task>` below (6 rows), `remain-on-exit on` so a pane that ended keeps
   its last words, and the task in the status line.
   `window open <task>` becomes the tmux client (`execv`): when the
   window does not run, one attached `new-session` creates it with its panes and options; when it runs, the client
   attaches to it.
   Both set `destroy-unattached on` in the same command chain, after the client is attached: closing the
   Terminal window (or detaching) ends the window and its two processes, and a client that cannot attach creates
   nothing – nothing of the platform stays on the computer.
   Without a terminal it opens Terminal with
   `window open <task>` (osascript), and without Terminal (no Mac) it names that command.
   Any task
   the person may read can be opened (the hub's read check, `GET /v1/tasks/{task}`, comes first), also from another
   computer where the agent tool is paired, and several windows run side by side.
5. **The text log.**
   `window log` reads the chat with `task_follow` from position 0 (from the beginning) and then live
   (waiting up to 10 s per read), prints prompts with their author by the name the web app shows (the verified profile names of the org: an agent
   by the name of its person, for whom it writes; a name an admin gave marked "(provisional)"; a device as `agent.dfx.swiss`; an ID only where no name is known),
   Claude's answers,
   tool calls (with a failed result's first line), file changes, operations (a `human.question` or `human.approval`
   with its question), their results, work VM runs and states, session states and errors; hook records are left out.
   Control characters are removed before printing: a session's output must not act on the person's terminal.
   Every
   time in the window is the computer's local time.
6. **Plain words** (acceptance 7).
   After each read the window states the task's situation when it changed, from
   `tasks.waiting_reason`, `diagnose.task_next`, `diagnose.start_stuck` and the hub's attention record of the task
   (its category and reason, the start page's situations): waits for a place to run (with the reason and its next
   step, for example `capacity_exhausted`), starting in its work VM, a start that is stuck (with the step of
   `diagnose`), works, waits for an answer to a question or an approval, its pull request waits for the merge, its pull
   request is open and lacks something else (with what is missing), waits
   for model quota (with the consent command where a person may choose), waits for the person it is assigned to, any
   other decision or a stuck task (with the reason, the browser names it), nobody started an agent on it yet (a
   prompt starts it), finished its turn, failed (reason, next step, a prompt starts it again), closed (a prompt opens
   it again).
   A failed read says that agent.dfx.swiss is not reachable, what it refused (an error with the hub's code,
   with the next step of `PlatformError` for the code and its reason), or that this computer stopped it (an error the
   tool raises before a request reaches the hub, without a code of the hub), that the session goes on there and that
   the window tries again every 2 s (the poll interval of `task follow`), and then goes on with the log once the hub
   answers again.
   The prompt line says "Sent" (queued behind waiting prompts as every prompt is; `task queue` lists
   them), "NOT sent" with the refusal, or "NOT confirmed" when no answer came (the hub not reachable, or Ctrl-C while
   sending: the prompt may have arrived, and the log above shows it when it did); the text is kept, Enter on an empty
   line sends it again, a text piped in ends with the input, a text longer than a prompt may be (65,536 characters,
   `tasks.PROMPT_MAX`) is refused at once and not kept,
   and a new text that is sent instead of it says that it replaces it.
   Ctrl-C (in either pane) and Ctrl-D (in the
   prompt line) are said in words and the pane goes on; a missing tmux or an unsafe private directory names
   `window install`, not the local session.
7. **Nothing stops the task from here.**
   The window has no stop, interrupt or close; closing it sends nothing.
   Ending
   the task is done as for every task (browser, `task close`, `session stop`).

## What this changes in earlier decisions
- **[§6 Punkt 7](../KONZEPT.md#k-6-b7) in the form of [E-43](../KONZEPT.md#e-43)**: the window is a second rendering of the
  standard view outside the browser - the text log above, one input line below -, and a prompt from the input
  line is the same signed prompt as one from the browser's input field.
  That this is a second place to write
  prompts is decided: the ban of §6 Punkt 7 (read-only, prompts only via the standard view) is removed by
  [E-52](../KONZEPT.md#e-52).
  The window has no Esc interrupt (the owner asked to read and to prompt); a turn is
  interrupted as before in the browser or with `session interrupt`.
- **The record of a window prompt** ([E-49](../KONZEPT.md#e-49)): the window is the person's agent tool, and the hub
  marks every prompt that comes through the person's agent as `via_agent` (`agent_hub/tasks/service.py`,
  `agent_hub/sessions/prompts.py`): the queue shows it, and the session's sender line says that the hub reports it came
  through their agent.
  Rights, queue and effect are those of a browser prompt, the author is the person or the
  person's agent (E-49 allows showing that an action came through the agent).
  **For the owner to confirm with the merge**; a window prompt without that mark
  needs a change at the hub, which this decision does not make.
- **[E-47](../KONZEPT.md#e-47)**'s sentence "Für Sessions in Plattform-VMs gelten §6 Punkt 7 und §10 unverändert"
  holds for §10; for §6 Punkt 7 it is moot since [E-52](../KONZEPT.md#e-52).
- **[E-46](../KONZEPT.md#e-46)** unchanged: the platform still stores and transmits text only; the window prints the
  text log the hub already holds and sends text prompts.
  It reads no screen and records nothing (no `pipe-pane`, no
  `capture-pane`).
- **The local session of [E-47](../KONZEPT.md#e-47) / [ADR-308](308-local-agent-desktop-launcher.md)** is removed
  (section "The local session is removed"); ADR-308 is superseded.
- **[E-32](../KONZEPT.md#e-32)** made concrete: on the computer runs only the window, while it is open – less than the
  one Claude session E-32 allows.
- **[§10](../KONZEPT.md#k-10)** unchanged: the session runs in a platform VM with harness and hooks; nothing on the
  computer executes anything for the session.
- **[E-50](../KONZEPT.md#e-50)**: another computer needs the paired agent tool to open a window; that is the open
  deviation "Kopplung und Schlüssel eines lokalen Agenten" of [KONZEPT part D](../KONZEPT.md#d-offen), not a new one.

## Typing into a session's terminal is allowed
The owner, 2026-12-02, on the rule that the platform allows no typing into the terminal of a platform session
([§6 Punkt 7](../KONZEPT.md#k-6-b7) and what follows from it): "die regel ist dumm und muss vollständig entfernt werden"
([E-52](../KONZEPT.md#e-52)).
Decided, not a point to confirm.

- **Removed.**
  The guest's UserPromptSubmit hook refused every text that was no registered platform prompt (`agent_guest.prompts`).
  It now accepts text typed straight into a session's tmux pane as a turn of no platform prompt: a fresh `prompt_id` that names no prompt, `session.hook` `allow`, `prompt_accepted`, no sender line.
  Changed 2026-12-05 by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) ([E-72](../KONZEPT.md#e-72)): such a turn acts as the agent of its task like every turn; the one person attached to write is named in the audit, and no personal credential of the typing person acts in it.
  A repeat of a used prompt is typed text as well.
  E2E-35 and ATK-38 now expect acceptance; the read-only and no-keystroke sentences of [E-43](../KONZEPT.md#e-43), [E-47](../KONZEPT.md#e-47),
  [E-51](../KONZEPT.md#e-51), ADR-016, ADR-025, ADR-036, ADR-064, ADR-105, ADR-308 and the specifications are removed or marked.
- **Kept, and why.**
  Only while the guest itself writes a registered prompt into that pane (`Delivery.writing`) is other text refused: the TUI may put back an interrupted or refused text, and a delivery mixed with it must not run but be typed again (this guard is about the guest's own delivery, not about who may type).
  For the same reason the text of a prompt whose delivery was refused is refused for 600 s (`Delivery.withdrawn`): a hook Claude Code calls late for text left in the TUI must not run that failed prompt as a turn after the runner was told `delivery_failed`.
  The one block text names each of the four causes: a platform prompt is being delivered into this session, the delivery of this same text just failed, this is an exact copy of joined notices the platform wrote itself ([ADR-5761](5761-notices-that-wait-together-arrive-in-one-turn.md)), or the check could not be made.
  It says when a text is taken again, and what to do instead with a copy of joined notices, which is not.
  Failing closed (ADR-064): with the hooks down nothing is accepted.
  A platform prompt that is a bash or slash command (`!…`, `/name …`) is still not delivered: such a text never reaches the hook, so its delivery could not be verified.
  Also kept, as different rules: who may write to a task (rights), the signed `prompt` events as the record of who wrote what through the platform (a typed turn is no such event;
  since [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) it acts as the agent of its task and the audit names the attached writer), the encryption towards the hub, and [E-46](../KONZEPT.md#e-46) (nothing of screen, terminal or video is recorded or transmitted: the typed text is no event of the task, the model's answer is the session's text log as for every turn).
- **Now possible, not built.**
  A typing terminal in the browser, keys such as Esc in the terminal, Shift+Tab, arrow keys and scrolling of the TUI, slash commands, and a guest or hub route that carries keys into a pane.
  None of it is built; the window needs none of it (it works with prompts).

## The local session is removed
The owner, 2026-12-02, asked whether the icon "DFX Agent" of the local session stays for now: "das kann weg".
So the
local session of [E-47](../KONZEPT.md#e-47) – the person's own Claude Code in a tmux session on the person's own
computer, carried to the platform by a bridge of the agent tool – is removed, and this program takes the place of its
icon on the desktop.

- **Agent tool.**
  `local install|start|bridge|list|open|input` and their modules (`local`, `localbridge`,
  `localtranscript`, `localhost`) are gone.
  What the window used of them is in `agent_platform.window`: `Local` (this
  computer as the commands see it), `choose_workgroup`, the Homebrew and tmux lookup (`Local.first`, `Local.tmux`) and
  the 0700 private directory (`Local.socket`).
  The errors `tmux_missing` and `local_unavailable` name the window and
  `window install`.
- **An existing installation ends cleanly.**
  `window install` (`window.retire_local_session`) removes the icon
  `~/Desktop/DFX Agent.command` (that file only; a directory of that name and every other file stay), ends the old
  private tmux server of local sessions (`tmux -S /tmp/dfx-agent-<uid>/tmux kill-server`, which ends the Claude Code
  sessions running in it) and sends SIGTERM to the process that holds the old bridge's lock
  (`/tmp/dfx-agent-<uid>/bridge.lock`, found with `lsof`; never this process), and says each in words ("Removed the
  old icon …", "Ended the local sessions …", "Ended the old bridge … (process N)"; `ended` in the answer).
  The windows'
  own server in the same directory (`window`) is not touched.
  Without `lsof` the bridge is not looked for; it ends by
  itself once its sessions are gone.
  The server and the lock are trusted only in a safe private directory
  (`Local.private_state`, the check of the windows' own socket: a directory, no link, this account's, closed to group
  and others, decided once from `lstat`); another account could prepare one in `/tmp` so that `window install` would
  end foreign processes, so an unsafe or unreadable one is left alone and named in words, a missing one silently.
- **Hub.**
  `POST /v1/tasks` takes no `local_session` any more (an old `local start` is refused, `400 request_invalid`);
  `POST /v1/sessions/{session}/local` and `/input`, the job `localsessions.unreachable`, the kept control of a local
  session, `409 session_local`, `403 input_forbidden`, `409 session_ended` and the attention rule for a local main
  session are gone.
  The hub no longer names the starter of a local session to the check of an event (E7): a person's
  `session.output`, `session.tool` or `session.status` is refused (`author_not_writer`), and `POST /v1/events` refuses
  `session.input` as before; the rules of both stay in the log's kind matrix, so the events of ended local sessions
  stay readable and verifiable in every client.
  Migration `0076_local_sessions_removed` ends every local session that is
  still live `failed` with the new session failure reason `local_session_removed` (a transition of the hub), fails its
  task with the same reason when that session is its newest main session and nothing else works in it (a prompt then
  starts the task on the platform), and lets `attention.backfill` derive their attention records again.
  The columns
  `local_session`, `local_seen_at` and `local_control` stay as history; nothing writes them.
- **Web.**
  No local-session input in the chat or the tab "Claude Code" and no line about it; an ended local session
  reads like every other session (its text log; a stored `session.input` reads as a prompt).
  The reasons
  `local_session_removed` and `local_unreachable` are said in words.
- **Contracts.**
  `api/session-local.*`, `api/session-input.*` and their fixtures, `local_session` of
  `tasks-create.request` and of the session row, `local` of the audit `task.create`, and the three error codes are
  removed; `local_session_removed` is added (`contracts/changes/ADR-484.md`).
  The event kind `session.input` and the
  right `local_session_starter` stay (stored events).

## Acceptance
Changed by E-56 (ADR-544): the window no longer asks for a text and has no `log`/`input` panes, so the tests of
points 1 to 7 that are struck through below (they belong to the text, the paste, the panes or the real tmux window of
this ADR) are replaced by those of ADR-544's acceptance table (`tests/platform/tool/test_window.py`,
`test_terminal_e2e.py`); `window log` keeps its tests.

- Point: 1. one program, one install command, asks for a text
  - How: `window install`, `DFX Cloud Task.command` runs `window new`
  - Test: `test_install_puts_the_program_on_the_desktop`, ~~`test_new_asks_for_the_text_and_creates_a_normal_task`~~ (replaced, ADR-544)
- Point: 2. the text is task and first prompt, sent once
  - How: `tasks.task_create`, one task ID, lookup before a resend, a paste is one text
  - Test: ~~`test_new_asks_for_the_text_and_creates_a_normal_task`~~ (replaced, ADR-544), ~~`test_a_lost_answer_is_looked_up_never_sent_twice`~~ (replaced, ADR-544), ~~`test_a_paste_is_one_text`~~ (replaced, ADR-544)
- Point: 3. nothing runs locally but the window
  - How: no device, no service; the panes are the agent tool
  - Test: `test_install_puts_the_program_on_the_desktop`, ~~`test_with_a_real_tmux_the_task_goes_on_when_the_window_is_gone`~~ (replaced, ADR-544)
- Point: 4. tmux window, live from the beginning, prompts; closing changes nothing
  - How: panes `log` and `input`, `destroy-unattached`
  - Test: `test_log_shows_the_text_log_from_its_beginning_and_live`, ~~`test_with_a_real_tmux_the_task_goes_on_when_the_window_is_gone`~~ (replaced, ADR-544)
- Point: 5. reopen later, any task, other computer, several
  - How: `window open <task>`
  - Test: ~~`test_open_any_readable_task_and_several_side_by_side`~~ (replaced, ADR-544), ~~real tmux test~~ (replaced, ADR-544)
- Point: 6. everything else as for a normal task
  - How: the same routes and events as `task create` / `task prompt`
  - Test: ~~`test_a_prompt_of_the_window_is_the_prompt_of_task_prompt`~~ (replaced, ADR-544)
- Point: 7. plain words
  - How: `situation` with the attention record, `problem`, "Sent"/"NOT sent", Ctrl-C, local times, the window's own next steps
  - Test: `test_log_says_every_situation_in_words`, `test_log_says_when_the_hub_is_unreachable_and_back`, ~~`test_input_keeps_a_prompt_that_was_not_sent`~~ (replaced, ADR-544), `test_times_are_the_local_time_of_this_computer`, ~~`test_the_window_names_its_own_install_for_tmux_and_the_directory`~~ (replaced, ADR-544)
- Point: removal: an existing installation ends cleanly
  - How: `retire_local_session`
  - Test: `test_install_ends_what_the_local_session_left`, `test_with_a_real_tmux_install_ends_the_old_local_sessions`
- Point: removal: live local sessions end with a reason
  - How: migration `0076_local_sessions_removed`
  - Test: `tests/platform/hub/sessions/test_local_sessions_removed.py`

## Rollout
Hub first: the migration ends the live local sessions with their reason, and the old routes are gone (an old bridge's
calls are refused, an old `local start` creates nothing).
Then the web client (no local-session input any more; with
the old web an attempt to write to a local session is refused by the hub).
Then the agent tool: a new release on the
person's Mac, then `window install`, which ends what the local session left there.
The runner (its sync codes drop the
local-session errors `input_forbidden`, `session_ended` and `session_local`, its records add the failure reason
`local_session_removed`) and the guest (E-52: the hook accepts text typed into the
pane as a turn without author, `agent_guest/prompts.py`, `delivery.py`, `policy.py`; a new guest contract version) go
out with the next runner release and the next guest golden; until then an old guest still refuses typed text, which
breaks nothing.
Since 2026-12-03 the web app changes too (its reader of names takes a profile an agent wrote
for its person): a web deployment.

## Alternatives considered
- **Stream the session's terminal into the window** (tmux of the VM attached over a relay): a terminal transfer –
  forbidden by [E-46](../KONZEPT.md#e-46) (the keystroke path is allowed since [E-52](../KONZEPT.md#e-52), but not built).
- **Extend the local session (ADR-308) to run Claude Code in the cloud**: the bridge, the transcript reader and
  `session.input` exist for a session on the computer; a cloud session has its text log and prompts already, so the
  bridge would only duplicate `task follow` and `task prompt`.
- **Keep the local session beside the program**: the owner decided against it ("das kann weg").
- **Drop the history of local sessions** (their columns, the kind `session.input`): stored logs and rows would no longer
  read or verify; the removal keeps them as history and takes nothing new.
- **A hidden flag on the task** ("created by the program"): the owner wants the same rules as a normal task; a flag
  would be the first difference.
- **Keep the tmux session after the Terminal window closes** (reattach instantly): two processes would stay and poll
  the hub while nobody looks – a service that stays.
  Reopening reads the log from its beginning again, which is what
  the owner asked for.
- **One pane with a mixed log and prompt line**: a terminal line editor over a scrolling log needs a full-screen
  program; two tmux panes do it with `print` and `input`.
- **A web view in a browser window instead of tmux**: the owner asked for tmux.

## Deviation from DESIGN.md
None.
