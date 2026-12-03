# ADR-484: A desktop program starts a normal cloud task, operated from a local tmux window

Status: Accepted (2026-12-02); the changes of [§6 Punkt 7](../KONZEPT.md#k-6-b7) (in the form of
[E-43](../KONZEPT.md#e-43)) and of the sentence on platform VMs in [E-47](../KONZEPT.md#e-47), and the `via_agent` mark
of a window prompt below are for the owner to confirm with the merge
Changed 2026-12-03: the text log names every author by the name the web app shows (decision 5), never an agent's
ID; the first use showed `member 01a23687` above the first prompt, the ID of the paired agent. The agent tool's and
the web app's readers of names now take a `member.profile` as the own name of the person its `ref` names, as
ADR-082 defines the self rule (`ref == acting(author)`) and ADR-073 rank 1 now says: an agent with its own identity
writes its person's name; before, the agent tool filed it under the agent and the web app dropped it.

- [KONZEPT](../KONZEPT.md): [E-51](../KONZEPT.md#e-51), [E-43](../KONZEPT.md#e-43), [E-49](../KONZEPT.md#e-49), [E-46](../KONZEPT.md#e-46), [E-47](../KONZEPT.md#e-47), [E-32](../KONZEPT.md#e-32), [E-50](../KONZEPT.md#e-50), [§6 Punkt 6](../KONZEPT.md#k-6-b6), [§6 Punkt 7](../KONZEPT.md#k-6-b7), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: `agent-platform window install` puts the program "DFX Cloud Task" on the desktop; a double click asks for a text, creates an ordinary platform task with it (`task create`: the text is the task and its first prompt) and opens a tmux window on the person's computer whose upper pane prints the task's text log from its beginning and live and whose lower pane sends each line as a prompt (`task prompt`). The task runs on the platform like every other; the computer runs only the window, and only while it is open. No hub, runner or guest change, no migration; the web app's reader of names takes a profile an agent wrote for its person (2026-12-03).

Decision for [E-51](../KONZEPT.md#e-51) (package CLD-01). (Numbered after its pull request, `adr/README.md`.)

## Context
- The owner, 2026-12-02: a program on the desktop, a text that is both the task and the first prompt, everything in the
  cloud, locally only a tmux window to read and prompt; the session goes on when the MacBook is down; every other rule
  as for a normally created task. Before: "ich will meinen mac freihalten [...] aber eben genau nicht auf meinem gerät".
- The local session of [E-47](../KONZEPT.md#e-47) ([ADR-308](308-local-agent-desktop-launcher.md)) is the opposite:
  the person's own Claude Code works on the person's computer, which is what the owner's words above exclude ("genau
  nicht auf meinem gerät").
- Everything the window needs exists already in the agent tool, with the same hub routes, permissions and checks as the
  web client ([agent-parity.md](../agent-parity.md), rows `task-create`, `task-prompt`, `session-follow`):
  `tasks.task_create` (`POST /v1/tasks` with the sealed `task.meta` and `prompt`), `tasks.task_prompt`
  (`POST /v1/tasks/{task}/prompts`, the composer's route and the hub's queue of waiting instructions),
  `tasks.task_follow` (the task's text log, E-46) and `tasks.task_answer` / `diagnose.task_next` (state, reason and
  next step). The private tmux directory of the local sessions (`localhost`, 0700) and the choice of the workgroup and
  the desktop file of `local install` (`local.choose_workgroup`, `local.Local`) exist as well.

## Decision
1. **The task is a normal task.** `window new` calls `tasks.task_create` with the person's text and nothing else (no
   placement, no mode, no flag): the hub creates and places it as for the browser or `task create`; it runs in a work
   VM with the platform harness, hooks, model gateway, subscriptions, billing, GitHub operations, checkpoints, working
   modes (none on by itself), end and close. The hub cannot tell the task from one created with `task create` (both
   come from the agent tool), and a prompt from the window is the same `prompt` event on the same route as one from
   the browser: signed by the person's agent tool on this computer (as itself when the agent has its own identity, else
   with the person's identity), queued by the same queue, and marked `via_agent` by the hub as every prompt of
   the person's agent tool (see "What this changes"). There is no other path into the session.
2. **The program.** `window install [--org] [--wg]` writes `~/Desktop/DFX Cloud Task.command` (0755), which runs
   `agent-platform window new --wg <wg>` by its absolute path; the workgroup is chosen once as for `local install`.
   Without tmux it runs `brew install tmux`. Nothing else is installed: no device, no LaunchAgent, no service.
3. **The text.** `window new` asks in the terminal ("What should the new task on agent.dfx.swiss do?"); Enter sends, a
   line ending in `\` goes on in the next line (as in Claude Code), and the lines of a paste, which arrive in one burst
   (the next line is there within 50 ms), stay one text; the terminal's line editor (`readline`, where Python has it)
   takes lines longer than the terminal's own line limit. The text is sent once. The task ID is made before
   the request: after a lost answer (`hub_unreachable`) Enter looks the task up under that ID; found, the task is
   there and its window opens; only an answer `not_found` sends it again, and any other answer is said and asked
   again. So it is never created twice: the hub answers a known task ID only for byte-identical events, which a second
   sealing does not give (`id_conflict`).
4. **The window.** A tmux session `w-<task_id>` on its own server `/tmp/dfx-agent-<uid>/window` (the 0700 directory of
   ADR-308, so local sessions and windows never meet), two panes running the agent tool as the person:
   `window log <task>` above and `window input <task>` below (6 rows), `remain-on-exit on` so a pane that ended keeps
   its last words, and the task in the status line. `window open <task>` becomes the tmux client (`execv`): when the
   window does not run, one attached `new-session` creates it with its panes and options; when it runs, the client
   attaches to it. Both set `destroy-unattached on` in the same command chain, after the client is attached: closing the
   Terminal window (or detaching) ends the window and its two processes, and a client that cannot attach creates
   nothing – nothing of the platform stays on the computer. Without a terminal it opens Terminal with
   `window open <task>` (osascript), as `local open` does, and without Terminal (no Mac) it names that command. Any task
   the person may read can be opened (the hub's read check, `GET /v1/tasks/{task}`, comes first), also from another
   computer where the agent tool is paired, and several windows run side by side.
5. **The text log.** `window log` reads the chat with `task_follow` from position 0 (from the beginning) and then live
   (waiting up to 10 s per read), prints prompts with their author by the name the web app shows (the verified profile names of the org: an agent
   by the name of its person, for whom it writes; a name an admin gave marked "(provisional)"; a device as `agent.dfx.swiss`; an ID only where no name is known),
   Claude's answers,
   tool calls (with a failed result's first line), file changes, operations (a `human.question` or `human.approval`
   with its question), their results, work VM runs and states, session states and errors; hook records are left out.
   Control characters are removed before printing: a session's output must not act on the person's terminal. Every
   time in the window is the computer's local time.
6. **Plain words** (acceptance 7). After each read the window states the task's situation when it changed, from
   `tasks.waiting_reason`, `diagnose.task_next`, `diagnose.start_stuck` and the hub's attention record of the task
   (its category and reason, the start page's situations): waits for a place to run (with the reason and its next
   step, for example `capacity_exhausted`), starting in its work VM, a start that is stuck (with the step of
   `diagnose`), works, waits for an answer to a question or an approval, its pull request waits for the merge, waits
   for model quota (with the consent command where a person may choose), waits for the person it is assigned to, any
   other decision or a stuck task (with the reason, the browser names it), nobody started an agent on it yet (a
   prompt starts it), finished its turn, failed (reason, next step, a prompt starts it again), closed (a prompt opens
   it again). A failed read says that agent.dfx.swiss is not reachable, what it refused (an error with the hub's code,
   with the next step of `PlatformError` for the code and its reason), or that this computer stopped it (an error the
   tool raises before a request reaches the hub, without a code of the hub), that the session goes on there and that
   the window tries again every 2 s (the poll interval of `task follow`), and then goes on with the log once the hub
   answers again. The prompt line says "Sent" (queued behind waiting prompts as every prompt is; `task queue` lists
   them), "NOT sent" with the refusal, or "NOT confirmed" when no answer came (the hub not reachable, or Ctrl-C while
   sending: the prompt may have arrived, and the log above shows it when it did); the text is kept, Enter on an empty
   line sends it again, a text piped in ends with the input, a text longer than a prompt may be (65,536 characters,
   `tasks.PROMPT_MAX`) is refused at once and not kept,
   and a new text that is sent instead of it says that it replaces it. Ctrl-C (in either pane) and Ctrl-D (in the
   prompt line) are said in words and the pane goes on; a missing tmux or an unsafe private directory names
   `window install`, not the local session.
7. **Nothing stops the task from here.** The window has no stop, interrupt or close; closing it sends nothing. Ending
   the task is done as for every task (browser, `task close`, `session stop`).

## What this changes in earlier decisions
- **[§6 Punkt 7](../KONZEPT.md#k-6-b7) in the form of [E-43](../KONZEPT.md#e-43)**: E-43 changed
  [§6 Punkt 6](../KONZEPT.md#k-6-b6): the standard view is the session's text log in the style of Claude Code with
  exactly one input field, the chat is the second view, prompts come only through that input field, the terminal takes
  no keystrokes, Esc interrupts the turn. The owner's words make a window on the person's computer a place to read and
  to prompt. This ADR reads the window as a second rendering of exactly that standard view outside the browser – the
  text log above, one input line below –, not as the terminal view of the session: the session's terminal is neither
  shown nor reachable, there is no keystroke path into it, and a prompt from the input line is the same signed prompt
  as one from the browser's input field. The rule's intent (no keystrokes into a session, prompts only as prompts)
  holds; its letter ("nur über dieses Eingabefeld") is widened by the window's input line, a second place to write
  prompts. The window has no Esc interrupt (the owner asked to read and to prompt); a turn is interrupted as before in
  the browser or with `session interrupt`. **For the owner to confirm with the merge**; if he reads §6 Punkt 7 as "the
  browser's input field only", the window would have to be read-only, which contradicts his words.
- **The record of a window prompt** ([E-49](../KONZEPT.md#e-49)): the window is the person's agent tool, and the hub
  marks every prompt that comes through the person's agent as `via_agent` (`agent_hub/tasks/service.py`,
  `agent_hub/sessions/prompts.py`): the queue shows it, and the session's sender line says that the hub reports it came
  through their agent. Rights, queue and effect are those of a browser prompt, the author is the person or the
  person's agent (E-49 allows showing that an action came through the agent). **For the owner to confirm with the merge**; a window prompt without that mark
  needs a change at the hub, which this decision does not make.
- **[E-47](../KONZEPT.md#e-47)**'s sentence "Für Sessions in Plattform-VMs gelten §6 Punkt 7 und §10 unverändert"
  holds for §10, and for §6 Punkt 7 only with the widening above. **For the owner to confirm with the merge** together
  with the point above.
- **[E-46](../KONZEPT.md#e-46)** unchanged: the platform still stores and transmits text only; the window prints the
  text log the hub already holds and sends text prompts. It reads no screen and records nothing (no `pipe-pane`, no
  `capture-pane`).
- **The local session of [E-47](../KONZEPT.md#e-47) / [ADR-308](308-local-agent-desktop-launcher.md)** unchanged: the icon "DFX Agent" and
  `local install|start|bridge|list|open|input` stay as they are, as a second way of working (own Claude Code on the
  own computer). The new program is a second icon, "DFX Cloud Task". Whether the local session stays is the owner's
  decision; nothing here depends on it.
- **[E-32](../KONZEPT.md#e-32)** made concrete: on the computer runs only the window, while it is open – less than the
  one Claude session E-32 allows.
- **[§10](../KONZEPT.md#k-10)** unchanged: the session runs in a platform VM with harness and hooks; nothing on the
  computer executes anything for the session.
- **[E-50](../KONZEPT.md#e-50)**: another computer needs the paired agent tool to open a window; that is the open
  deviation "Kopplung und Schlüssel eines lokalen Agenten" of [KONZEPT part D](../KONZEPT.md#d-offen), not a new one.

## Acceptance
| Point | How | Test |
|---|---|---|
| 1. one program, one install command, asks for a text | `window install`, `DFX Cloud Task.command` runs `window new` | `test_install_puts_the_program_on_the_desktop`, `test_new_asks_for_the_text_and_creates_a_normal_task` |
| 2. the text is task and first prompt, sent once | `tasks.task_create`, one task ID, lookup before a resend, a paste is one text | `test_new_asks_for_the_text_and_creates_a_normal_task`, `test_a_lost_answer_is_looked_up_never_sent_twice`, `test_a_paste_is_one_text` |
| 3. nothing runs locally but the window | no device, no service; the panes are the agent tool | `test_install_puts_the_program_on_the_desktop`, `test_with_a_real_tmux_the_task_goes_on_when_the_window_is_gone` |
| 4. tmux window, live from the beginning, prompts; closing changes nothing | panes `log` and `input`, `destroy-unattached` | `test_log_shows_the_text_log_from_its_beginning_and_live`, `test_with_a_real_tmux_the_task_goes_on_when_the_window_is_gone` |
| 5. reopen later, any task, other computer, several | `window open <task>` | `test_open_any_readable_task_and_several_side_by_side`, real tmux test |
| 6. everything else as for a normal task | the same routes and events as `task create` / `task prompt` | `test_a_prompt_of_the_window_is_the_prompt_of_task_prompt` |
| 7. plain words | `situation` with the attention record, `problem`, "Sent"/"NOT sent", Ctrl-C, local times, the window's own next steps | `test_log_says_every_situation_in_words`, `test_log_says_when_the_hub_is_unreachable_and_back`, `test_input_keeps_a_prompt_that_was_not_sent`, `test_times_are_the_local_time_of_this_computer`, `test_the_window_names_its_own_install_for_tmux_and_the_directory` |

## Rollout
The agent tool changes: a new release of the tool (`agent-platform` on the person's Mac, then `window install`). Since
2026-12-03 the web app changes too (its reader of names takes a profile an agent wrote for its person): a web
deployment. No hub, runner or guest deployment and no migration; the order does not matter.

## Alternatives considered
- **Stream the session's terminal into the window** (tmux of the VM attached over a relay): a keystroke path into a
  platform session and a terminal transfer – forbidden by [§6 Punkt 7](../KONZEPT.md#k-6-b7) and
  [E-46](../KONZEPT.md#e-46), and a second path into the session beside prompts.
- **Extend the local session (ADR-308) to run Claude Code in the cloud**: the bridge, the transcript reader and
  `session.input` exist for a session on the computer; a cloud session has its text log and prompts already, so the
  bridge would only duplicate `task follow` and `task prompt`.
- **A hidden flag on the task** ("created by the program"): the owner wants the same rules as a normal task; a flag
  would be the first difference.
- **Keep the tmux session after the Terminal window closes** (reattach instantly): two processes would stay and poll
  the hub while nobody looks – a service that stays. Reopening reads the log from its beginning again, which is what
  the owner asked for.
- **One pane with a mixed log and prompt line**: a terminal line editor over a scrolling log needs a full-screen
  program; two tmux panes do it with `print` and `input`.
- **A web view in a browser window instead of tmux**: the owner asked for tmux.

## Deviation from DESIGN.md
None.
