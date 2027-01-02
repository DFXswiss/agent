# ADR-105: A task looks like Claude Code started locally

Status: Superseded by [E-46](../KONZEPT.md#e-46) as far as it rests on the terminal recording (2026-12-01; accepted 2026-11-27, revised the same evening for the client's acceptance criterion); the default view changed on 2026-12-02: the task page opens on "Details", "Claude Code" is chosen (addendum below)
Changed 2026-12-12 by pull request #1014 ([E-43](../KONZEPT.md#e-43), change of 2026-12-12): decision 1 "Whole window" no longer holds by default – the tab stands in the app's frame (header and navigation stay), fills the height left there and opens at the newest line;
the whole window (`fixed inset-0`) is a choice ("Full screen", left with the same button or Esc), as [spec/06-web.md](../spec/06-web.md) §5.2a says.
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): §6 Punkt 7 no longer makes the view read-only and the "no keystroke path" of this ADR is no rule any more; the keys and modes of "What stays different" (scrolling the TUI, Shift+Tab, arrow keys, slash commands, a typing terminal) are now allowed but not built.
Changed the same day by [ADR-484](484-cloud-task-window.md): the local session's text message is gone with the local session.
Changed 2026-12-27 by pull request #3390 ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section 13): a task of the second agent program has the same tab, under that program's name.
The text below is the decision as it was.

- [KONZEPT](../KONZEPT.md): [E-43](../KONZEPT.md#e-43), [§6 Punkt 6](../KONZEPT.md#k-6-b6), [§6 Punkt 7](../KONZEPT.md#k-6-b7), [E-46](../KONZEPT.md#e-46)
- Deviates from DESIGN.md: no
- Summary: (As decided on 2026-11-27; since 2026-12-02 the task page opens on "Details" and "Claude Code" is the second tab, the chat the third – addendum "The plain link opens the task".)
  The task page opens on "Claude Code", indistinguishable from the local terminal: the main session's real TUI over the whole page, the TUI's own input box replaced in place by the web input in its exact look (one input only), the TUI's status line below it; Enter sends a signed prompt, Esc interrupts; no keystroke reaches the pane; the chat is the second tab; view type `task.terminal`

> **Superseded as far as it rests on the terminal recording (E-46, 2026-12-01).**
> The tab "Claude Code" no longer
> shows the recorded TUI (`TerminalView`, xterm.js, the input laid over the TUI's box): there is no recording any
> more.
> It shows the task's **text protocol** in the look of Claude Code (dark, terminal font, its colours and
> symbols) - prompts, outputs, tool calls (since 2026-12-12 only their facts, no result text), hook decisions, file
> changes - with the one input docked
> at the bottom (Enter sends a signed prompt, Esc interrupts).
> Tab id `terminal` and view type `task.terminal` stay for
> links.
> The session detail has no Terminal tab any more; its chat is the text protocol.
> "What stays different" below
> describes the recorded view and no longer applies.
> The text below is the original decision.

Decision for [E-43](../KONZEPT.md#e-43).
Changes the default view of [§6 Punkt 6](../KONZEPT.md#k-6-b6); keeps
[§6 Punkt 7](../KONZEPT.md#k-6-b7) (the terminal view is read-only) and [ADR-016](016-stored-read-only-terminal.md)
(no keystroke path) unchanged.

## Context
- Every session runs the interactive Claude Code TUI in a tmux pane of 160 × 48
  ([ADR-025](025-interactive-tui-with-gateway-metrics.md)); its output is recorded and shown read-only with xterm.js
  ([ADR-016](016-stored-read-only-terminal.md)).
- The client wants the task page to look like Claude Code started locally once the session exists, the first input
  (home composer) unchanged; of terminal view with an input (A), chat restyled (B) and an interactive terminal (C) the
  client chose A, and set as acceptance: indistinguishable from the local terminal in the browser – the whole area,
  one input only, the same operation as far as the security model allows, also on a phone.
- Claude Code 2.1.330 draws a full-screen TUI (alternate screen): the conversation from the top, at the bottom of the
  pane its input box – a rule `─`, the prompt marker `❯`, a rule – and below it the status line (mode and hints); it
  scrolls its conversation itself on mouse wheel events.

## Decision
> **Changed on 2026-12-02 (default view):** the task page no longer opens on "Claude Code"; an absent `tab` opens the
> tab "Details", the task itself (addendum "The plain link opens the task" below).
> Everything else of decision 1 holds
> for the tab "Claude Code" when it is chosen (`?tab=terminal`).

1. **Whole window.**
   The task page opens on the tab **Claude Code** (`?tab=terminal`, absent `tab` = this tab).
   While
   it is open the page is the terminal over the whole window (`fixed inset-0`) with one slim dark bar: back to the
   tasks, the title, the tabs.
   Header, task menu and notices are on every other tab.
   The screen is the real TUI output
   (`TerminalView` variant `task`): no label, no mode controls, no frame; theme, terminal font (SF Mono, Menlo,
   Monaco, Cascadia Mono, Consolas, DejaVu Sans Mono, Liberation Mono) and line height 1 of a local terminal; the font
   fits all columns and rows into the window, on a phone the rows into its height (the columns scroll sideways).
2. **One input, where Claude Code has it.**
   After every write the view reads its screen and finds the TUI's input box
   with the guest's rule (`input_box` of `src/agent_guest/delivery.py`: the last `❯` row below a `─` rule, up to the
   next rule; `core/terminal/screen.ts`).
   The web input (`ClaudeInput`) is drawn exactly over these rows – the rules
   and the marker copied with the colours the TUI drew, the text in the cell grid – and grows upwards with the text as
   the TUI's box does; the TUI's own status line below stays visible.
   So the page never shows two inputs.
   While the
   screen shows no box (the start, an agent that ended) the same input is docked below the screen.
   On a phone its text
   stays in view while the columns scroll (sticky).
   Failures and "offline" are lines in the TUI's style (`⎿`).
3. **Operation.**
   Enter sends the text as a signed `prompt` (the chat's path, `useComposer`); Shift+Enter or Alt+Enter
   start a line; Enter while an IME composes belongs to the IME; Esc anywhere on the page interrupts the main session's
   turn (`POST /v1/sessions/{id}/control {"action":"interrupt"}`, the guest presses `Escape` in the pane).
   Nothing reaches
   the terminal as a keystroke (ADR-016).
4. **Start.**
   Until the main session works, and after its start failed, the start is shown as terminal lines above
   the screen (countdown, current step, waiting reason with its action, steps; "Retry" for writers).
5. The chat stays complete as the second tab (the third since 2026-12-02, after "Details" and "Claude Code";
   addendum "The plain link opens the task"); the session detail keeps its Terminal tab with history and replay.
   The UI
   health report names the tab `task.terminal` (`contracts/enums/ui-views.json`, change note `contracts/changes/E-43.md`).

## What stays different from Claude Code locally
Without a keystroke path into the pane (§6 Punkt 7, ADR-016) these do not work in the browser:
- **Scrolling the conversation inside the TUI.**
  Claude Code 2.1.330 scrolls on mouse wheel events it reads from the
  pane; the browser sends none.
  Earlier output: the Chat tab, or the session detail's History (replay).
- **Keys other than Enter, Shift+Enter, Alt+Enter and Esc:** Shift+Tab (mode cycling), arrow keys (prompt history,
  menus), Tab and `@` completion, Ctrl+R, Ctrl+C / Ctrl+D, `?` shortcut help, Ctrl+O transcript, pasting images.
- **Slash commands and `!` bash mode:** the platform starts Claude Code with `--disable-slash-commands`, and the guest
  refuses texts that Claude Code would run as a command (`deliverable`), since they might bypass the prompt hook.
- **Interactive menus of the TUI** (a question with options): answered in the chat / with the platform's own cards, not
  with arrow keys in the terminal.
- **Typing while the guest delivers:** the prompt appears in the TUI's own box only for the moment the guest pastes it;
  the web input is already empty then.
- **The caret** is the browser's text caret, not the TUI's block cursor.
- **Phone width:** the pane has 160 columns for every viewer and the recording (ADR-016), so a phone shows them at a
  readable size and scrolls sideways; the TUI cannot be re-laid out per viewer.

## Consequences
- The home send sequence (WEB-04) navigates to the task page, which opens on Claude Code with the start lines (since
  2026-12-02 explicitly with `?tab=terminal`; the plain link opens "Details", addendum below).
- Tests and E2E specs that rely on the chat or the header open the Chat tab (`openChat`).
- The input's geometry depends on the TUI's box rule; when a Claude Code upgrade changes the box, the input docks below
  the screen (no box found) until `core/terminal/screen.ts` follows – the Claude Code upgrade gate covers it with the
  recorded screen of the pinned version (`web/e2e/fixtures/claude-code-2.1.330.out`).
- Evidence (local terminal and browser side by side, Playwright): [acceptance/E-43](../acceptance/E-43/README.md).

## Alternatives considered
Chat restyled like the CLI (B; not chosen); keystrokes into the terminal (C; contradicts §6 Punkt 7 and ADR-016, not
chosen); an input box below the terminal in addition to the TUI's own box (the first version of this ADR: two inputs,
rejected by the client's acceptance).

## Deviation from DESIGN.md
None.

## Addendum 2026-12-01: the full session as text (owner's decision)

Asked whether the tab "Claude Code" should go away (the chat shows the text protocol instead) or stay as a live
terminal view without history, the owner answered: "beides ist falsch, ich will das volle claude code, aber in text".

Decision:

- The tab stays the default view of a task (until 2026-12-02, see the addendum "The plain link opens the task").
  It is built from Claude Code's own text log (the events of the session),
  never from a terminal recording ([E-46](../KONZEPT.md#e-46)): real, selectable text in the layout and markers of
  Claude Code, rendered by the web client; no terminal emulator, no stored screen, no pictures.
- One source: the tab and the chat render the same timeline (`selectTimeline`).
  The tab is the full view: it also
  shows every stored hook record, which the chat leaves out (only `deny`).
  Since 2027-01-01 the runner stores no routine hook and no summary of them (ADR-3022), so the tab no longer shows these.
- Live and usable: new events appear as they arrive; the one input at the bottom sends a signed prompt, as the chat
  does (the text message of a local session's starter, `session.input` of
  [ADR-308](308-local-agent-desktop-launcher.md), is gone with the local session, [ADR-484](484-cloud-task-window.md)).
  Whoever may write in the chat may write there.
- Complete: nothing is cut silently.
  Long text is folded in the view and shown in full on demand ("Show more",
  "Download") as far as the event holds it.
  Where the event holds less than Claude Code produced, the cut is marked
  (`truncated`, `[clipped: <n> more characters]`).
  The places that still cut today are listed below; making them
  retrievable in full is a follow-up (see the pull request that adds this addendum).

What the event stream does not yet carry in full (2026-12-01):

- What: assistant text
  - Where: `agent_guest/transcript.py` `MAX_TEXT`, `cut`
  - Today: cut at 64 KiB per message, `truncated: true`
- What: tool input and result
  - Where: `agent_guest/contentfree.py` `tool_record` (called by `transcript.py` `_tool`)
  - Today: since 2026-12-12 (ADR-025 addendum) no content at all: the facts of the input and the line count of the whole result, no 64 KiB cut
- What: non-text tool results (images)
  - Where: `agent_guest/contentfree.py` `result_text`
  - Today: a placeholder `[image]`, counted as one line
- What: thinking blocks, side chains (Claude Code's own subagents)
  - Where: `agent_guest/transcript.py` `TranscriptParser.feed`
  - Today: not journaled
- What: text typed straight into a session's pane ([E-52](../KONZEPT.md#e-52))
  - Where: `agent_guest/transcript.py` `_user` (only counts the turn)
  - Today: not journaled
- What: compaction and other system entries
  - Where: `agent_guest/transcript.py` `_other`
  - Today: not journaled
- What: the body as a whole beyond 256 KiB sealed
  - Where: `agent_runner/sessions/clip.py` `clip`
  - Today: largest field clipped with a marker
- What: model, context use and cost of the session
  - Where: no session event
  - Today: not in the tab; the costs are in the tab Costs

The full text stays in the session's transcript in the guest (`<session base>/home/.claude/projects/...`), and the
context checkpoints carry it (`agent_guest.contexts`, ADR-072).

## Addendum 2026-12-02: drawn the way Claude Code draws a conversation (owner's finding)

The owner, looking at the tab of a running task: "diese ansicht entspricht nicht dem claude code design".
The tab
rendered the chat's cards in dark colours: prompts were grey bubbles with an author line, tool calls bordered boxes with
the raw tool name and JSON, hook decisions and platform events plain or centred lines, waiting instructions a bordered
panel with badges, every item with a time in milliseconds, and no line below the input.

Decision (E-46 stays: text only, nothing of a screen is recorded or transferred):

- **The reference is the real program.**
  Claude Code 2.1.330 (the version of `images/versions.json`) was run against the
  repository's model double (`agent_doubles.model`) with a scenario of every kind of item, its screens read in a work VM
  and its dark theme read from the program.
  The pull request of this addendum compares every item (Claude Code, the
  tab before, the tab after); `web/tests/ui/claude-code-look.txt` is the reference as text, written by hand from those
  screens, and `web/tests/ui/claude-look.test.tsx` renders every kind of item and compares its lines, markers, indents,
  colours and bold with it.
- **Drawn the way Claude Code draws it** (06-web.md section 5.2a): renderers of their own for the tab
  (`ui/claude-items/<kind>.tsx`, `Timeline look="claude"`), the colours of Claude Code's dark theme, `●`, `⎿`, `❯`, `✻`,
  columns in `ch`, one blank line between items.
  Claude Code's normal view folds runs of reading, searching, shell and
  MCP calls into one line ("Read 1 file, called platform 2 times · 1 failed", `core/chat/claude.ts` `groupTools`);
  every other tool (`Agent`/`Task`, `TodoWrite`, `WebFetch`, …) is a `● Name(args)` of its own, and an edit is drawn
  once, as its file change (`withoutFileCalls`: the guest journals it as a tool call and as a file change).
  A click
  opens a run, Ctrl+O switches the detailed transcript as in Claude Code.
  Each finished turn ends with "✻ Worked for
  12s · done 21:22", measured from its prompt to the end of the main session's own last work in it (platform events
  that come later, such as a work VM stopped for idleness, and a platform subagent's work, which runs on as a session of
  its own, do not count).
  A prompt that stands between two answers of the same
  turn of Claude Code (`session.output` `turn`) was written while that turn ran; once delivered it stands right after
  the turn's last answer, where Claude Code shows it (`deliveredOrder`), and its turn counts from the end of the one it
  waited for.
  Every other prompt stays where it was written: a prompt written during a turn before that turn's first
  answer cannot be told from the turn's own prompt (a failed start's retry, a refused prompt and paging make counting
  prompts unreliable), so it splits that turn's line; several prompts written during one turn all stand after it, and
  the turn lines after them count from the last of them.
  A withdrawn prompt starts no turn and stays where it was
  written (the tab knows it from the task's queue, `GET /v1/tasks/{task}/queue`; until that queue is read it is drawn
  like the other prompts).
  A tool call after a
  turn's last answer and before the next prompt's first answer counts to the next turn: the timeline cannot tell it
  from that turn's start, and Claude Code ends a turn with an answer.
  While the session works the spinner line, counted from the start of the running turn, stands above
  the input; the lines above the input take at most 40 % of the height and scroll on their own, so a long queued
  prompt never pushes the input out of view, in a labelled region a keyboard reaches (at least 44 pixels high, a touch
  target).
  Below the input the status line names the permission mode the platform
  runs Claude Code in ("⏵⏵ don't ask on", `agent_guest/driver.py`), "esc to interrupt" and "ctrl+o to expand".
- **Languages:** Claude Code's own words stay English in both languages, as the program shows them everywhere; the
  platform's own words follow the reader's language (`claude.de.json`: a run of file changes, a hook decision; the
  sender, state and "Withdraw" of a queued message), so a German line may mix both, as next to Claude Code itself.
  The texts of the area `claude` are lazy (`web/src/core/i18n/lazy/claude.ts`, 06-web.md section 12.2): they load
  with the tab, not with the first load, so the initial JavaScript stays within its guard.
- **Where the platform's own information went** (none is lost):

  - Information: who wrote a prompt
    - Where now: the right-aligned dim line above it in the detailed transcript (Claude Code's own place for time and model there); the tab Chat
  - Information: exact times (milliseconds)
    - Where now: the same dim line above prompts, answers and platform items in the detailed transcript, and after each hook decision there; "done 21:22" of each turn; the tab Chat
  - Information: the model of an answer, a subagent's place
    - Where now: the same dim line ("Opus 5.5", "Subagent 1.2"); a subagent's items are indented by two columns per level
  - Information: hook decisions other than a denial, routine summaries
    - Where now: dim `⎿` lines of the detailed transcript (a denial: Claude Code's own "1 action not run · permission denied" below its run)
  - Information: platform events (operations, checkout finished, work VM jobs and states, test runs, browser, Mac)
    - Where now: the forms Claude Code gives its own: a tool call `● Type(subject)` with `⎿` lines, "● … finished: Done" as Claude Code reports a finished background task, dim `✻` status lines
  - Information: instructions of other people waiting
    - Where now: Claude Code's queued messages above the input: `❯ text` dimmed, `⎿ Queued · <sender> · <state>` with "Withdraw", and the hub's mark of a prompt that has not reached the AI for its fixed period as a line below in the warning colour
  - Information: waiting for a person (GitHub), missing model access
    - Where now: `●` notices in Claude Code's warning colour with their controls below `⎿`
  - Information: session failed, guest errors
    - Where now: `●` and the text in Claude Code's red or warning colour, as it shows an API error; the cause of a failed start the runner names a red `⎿` line below it, as Claude Code writes the error of a call

- **Forms only the platform has** (Claude Code offers nothing to copy) take the simplest form a user of Claude Code
  reads without explanation: a tool call for an action with a result, a notification line for the end of one, a `✻`
  status line for a state, its queued message for a waiting instruction, its warning notice for something a person must
  do.
  Controls and boxes the tab reuses from the chat (the waiting card's connect controls, the log of a job or test
  run) are drawn as lines inside it: no frame, no fill, no rounding, a control in the permission blue (`CLAUDE_LINES`,
  `index.css`).
- **Still different, and why:** thinking is not in the event stream (the table of 2026-12-01 above; Claude Code shows "Thought for
  1s" and in the detailed transcript `∴ …`); a running tool call is journaled only with its result (Claude Code shows it
  while it runs).
  Drawing both needs the guest to journal them (`agent_guest/transcript.py`), a change of the guest, its
  journal contract and the golden image; on 2026-12-02 the owner was asked whether to make it in this change (option
  A) or keep this change to the web client (option B).
  That decision is open; until then B holds, and both stay a
  deviation from the acceptance of this addendum.
  Claude Code's own subagent call (`Agent`) shows "Backgrounded agent
  …" below its head and later "Agent "…" finished"; the tab shows the head and the call's result below it, the one
  thing the guest journals of the call (`session.tool`), as the fixture's section `agent` records.
  Further: code in a
  diff or an answer is not syntax-coloured; the
  spinner's verb is "Working" and its tokens are not known; the status line leaves out "(shift+tab to cycle)", which
  does nothing in the browser, and adds "ctrl+o to expand" as a line button, because a touch screen has no Ctrl+O and
  the detailed transcript holds the hook decisions; the end of a turn always says "Worked for" (Claude Code varies the
  verb, "Baked for"), and its time is the reader's time of day (with the date when not today); the meta line of the
  detailed transcript names the model as Claude Code names it in its header ("Opus 5.5", not the ID
  "claude-opus-5-5") and gives the time with milliseconds, the platform's exact time; the line number and sign of an added or removed diff row are lighter
  than Claude Code's green and red (`DIFF_ADDED_SIGN`, `DIFF_REMOVED_SIGN`) to reach WCAG AA on its diff backgrounds;
  the Markdown of an answer is styled by `index.css`, which the reference test does not read (it compares the text and
  the inline styles of each item); the secondary colour
  on the prompt bar is a little lighter (`#a6a6a6` for `#999999`) to reach WCAG AA; a link in an answer is underlined,
  since its colour alone would not tell it from the text (WCAG 1.4.1), and a line button's touch target reaches 12
  pixels above and below its line (06-web.md section 12), under a prompt bar drawn over it; the area above the input
  is a labelled region a keyboard reaches, so it scrolls also without a control in it, and as such a touch target at
  least 44 pixels high: while it holds only the spinner line, the input stands 4 pixels lower than Claude Code's line
  grid would put it; Claude Code's header line "◐ medium · /effort" and its tips are left
  out.
  Since the owner's decision of 2026-12-12 (ADR-025 addendum: the hub stores no copy of code, git does) a new
  event keeps no result text and no patch, so below a successful call the tab shows "N lines of output" (for `Read`
  "Read N lines") instead of the output, and a written or edited file `⎿ Wrote path` / `⎿ Updated path` instead of the
  diff rows; an event stored before that decision shows its output and diff as stored.
  The text of a queued message comes from the loaded part of the timeline: while
  its prompt is not loaded yet (a long queue, the first load), the bar shows `❯` without text above its line
  `⎿ Queued · <sender> · <state>`.
  An edit's file change is never folded into a run of file changes, also when two
  edits follow without text between them (`editedFiles`): each edit call is paired with its own file item, the first
  one of its session and path in the unbroken run of file items and hook records of its session directly after the
  call (else the nearest one in such a run directly before it, when the scanner reported the change first), passing
  over the items of other sessions, such as a platform subagent's work journaled in between; a run of file changes
  without an edit call (a checkout, a formatter) folds as in the chat, also when Claude edits one of its files just
  before or after it, since a prompt or the session's own tool call, operation or answer stands between them.
- **Operation stays as it was:** one input, Enter sends a signed prompt, Esc interrupts, the same permissions; Ctrl+O
  only switches what is shown.

## Addendum 2026-12-02: the plain link opens the task (owner's decision)

Given the link `/o/<org>/t/<task>` of a task, the owner landed on "Claude Code" and said: "wenn ich sage gib mir den
link zum task dann will ich den task, nicht claude code".
Offered to hand out links with `?tab=details` instead: "nein,
ich will dass es der default der plattform so macht".

Decision (changes decision 1 as far as it sets the default; recorded in [KONZEPT E-43](../KONZEPT.md#e-43) with the
same words and date, which changes [§6 Punkt 6](../KONZEPT.md#k-6-b6) while part A keeps the client's wording):

- **The task is the tab "Details".**
  Its specification calls it "the task itself as a ticket" ([06-web.md](../spec/06-web.md)
  section 5.2b), and the task lists already link it; no other view of the code or the [KONZEPT](../KONZEPT.md#e-43) is the task.
  It is the
  first tab and opens for `/o/:org/t/:task` without `tab` or with an unknown one; "Claude Code" follows it, then
  "Chat".
- **Every link follows it.**
  The client resolves every task link, so the default holds wherever a link comes from.
  The places that produce one give the plain link: the web app's own links and the push notification
  (`agent_hub/push/sender.py`); a link pasted from outside is resolved the same way.
  The `task_url` of a commit status
  is the template a repository's CI configuration names (`agent_runner/ci/repos.py`, which fills in only `{task_id}`):
  its documented example was `https://agent.dfx.swiss/tasks/{task_id}`, no route of the web client, and is now the
  plain task link `https://agent.dfx.swiss/o/<org id>/t/{task_id}` (the organization written into the configuration),
  which opens "Details"; a configuration written after the old example needs the same change.
  The agent tool, the
  session tools and mails produce no task link today.
  A link with `tab` opens that tab as before (`?tab=terminal`
  "Claude Code").
- **Starting an agent opens "Claude Code".**
  After the home composer, an analysis or the hosted orchestrator started
  an agent, the client goes to `?tab=terminal`: the person chose to work with the agent and sees its start there
  (06-web.md WEB-04).
  This is no link handed out; the plain link of the same task opens "Details".
- The UI health report names a task page without `tab` `task.details` (`contracts/enums/ui-views.json`, order of
  `patterns`, `contracts/changes/TASK-DEFAULT-DETAILS.md`).
