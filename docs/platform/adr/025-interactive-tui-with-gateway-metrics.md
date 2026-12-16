# ADR-025: Interactive TUI with gateway-based metrics

Status: Accepted (2026-11-21); addendum 2026-12-12 (tool and file events carry no file contents)
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): the native terminal view of KONZEPT §6 is no longer read-only by rule.
The text below is the decision as it was.

- [KONZEPT](../KONZEPT.md): §6
- Deviates from DESIGN.md: no

## Context
- KONZEPT §6 requires a native Claude Code terminal view (read-only) next to the chat; Spike B ran Claude Code interactively in tmux.
- Spike C recommended `--input-format/--output-format stream-json` for robust injection and metrics (`stream_event` cost, `get_context_usage`), but that mode has no native terminal view.

## Decision
- Sessions run the **interactive TUI** in tmux (ADR-016).
- Metrics come from the **model gateway** (tokens, cost, provider, context per request; ADR-010); chat outputs and tool events from the **transcript JSONL** read by the root control process plus HTTP hooks; file changes from PostToolUse plus a periodic workspace scan.
- Prompt delivery: register the prompt hash, then initial prompt as argv on start; later prompts typed with `tmux send-keys -l` in 40-character chunks when single-line and ≤ 200 characters, otherwise as bracketed paste; Enter with capture-pane verification (≤ 3 retries).
  The UserPromptSubmit hook accepts only registered hashes (normalising the pasted-content wrapper).

## Consequences
- Native view and metrics without trusting the session.
- TUI automation depends on Claude Code's input behaviour; covered by E2E on every Claude Code upgrade.

## Alternatives considered
stream-json only (no native view), stream-json plus a rendered pseudo-terminal (not native), statusline command for context % (needs an exec exception, Spike B).

## Addendum 2026-12-12: tool and file events carry no file contents
**Owner decision of 2026-12-12, binding, verbatim:** „agent hub soll keine code kopieren speichern, das macht git“.
The
hub stores no copy of code or of file contents, in no form, also not encrypted.
Measured on the production hub the
same day: the events of kind `session.tool` held 6.5 GB (input and result up to 64 KiB each, among them every file a
session read, wrote or searched), those of kind `session.file` 311 MB (the patches of file writes and edits, up to
64 KiB).
This addendum changes what the tool and file events of this ADR carry; checkpoints are the subject of the
companion change for ADR-072 and ADR-111 §1.

**What a record carries.**
One module defines it, `src/agent_guest/contentfree.py`, and every layer applies it:

- `session.file`: `{path, op, sha256, size}` (a deletion with `null` digest and size), or the summary of many files
  `{path, op: "summary", files, deleted, bytes, paths, reason}`.
  No patch.
  The workspace scanner computes none and keeps
  no file contents in memory (its known state is mtime, size and digest per file; the 32 MiB text cache of HOT-55
  existed only for the patches and is gone).
- `session.tool`: `tool_use_id`, `name`, `is_error`, `duration_ms` and
  - `input`: the JSON text of the input's *facts*, by an **allow-list per tool** - a tool not on the list keeps no fact
    at all, so an unknown tool stores no free content:

    - Tool: `Read`
      - Kept: `file_path`, `offset`, `limit`, `pages`
      - Counted instead of the content: -
    - Tool: `Write`
      - Kept: `file_path`
      - Counted instead of the content: `content_lines`
    - Tool: `Edit`
      - Kept: `file_path`, `replace_all`
      - Counted instead of the content: `old_lines`, `new_lines`
    - Tool: `MultiEdit`
      - Kept: `file_path`
      - Counted instead of the content: `edits`
    - Tool: `NotebookEdit` / `NotebookRead`
      - Kept: `notebook_path`, `cell_id`, `cell_type`, `edit_mode` / `notebook_path`, `cell_id`
      - Counted instead of the content: `source_lines`
    - Tool: `Glob`
      - Kept: `pattern`, `path`
      - Counted instead of the content: -
    - Tool: `Grep`
      - Kept: `pattern`, `path`, `glob`, `type`, `output_mode`, `-i`, `-n`, `-A`, `-B`, `-C`, `context`, `multiline`, `head_limit`, `offset`
      - Counted instead of the content: -
    - Tool: `LS`
      - Kept: `path`
      - Counted instead of the content: -
    - Tool: `Bash`
      - Kept: `command` (only the program name, below), `description`, `timeout`, `run_in_background`
      - Counted instead of the content: `command_lines`
    - Tool: `BashOutput`, `KillBash`/`KillShell`
      - Kept: `bash_id` / `shell_id`
      - Counted instead of the content: -
    - Tool: `WebFetch`
      - Kept: `url` (not the prompt)
      - Counted instead of the content: -
    - Tool: `WebSearch`
      - Kept: `query`, `allowed_domains`, `blocked_domains`
      - Counted instead of the content: -
    - Tool: `Task`/`Agent`
      - Kept: `description`, `subagent_type` (not the prompt)
      - Counted instead of the content: -
    - Tool: `TodoWrite`, `AskUserQuestion`
      - Kept: -
      - Counted instead of the content: `todos`, `questions`
    - Tool: `ExitPlanMode`
      - Kept: -
      - Counted instead of the content: -
    - Tool: `Skill`
      - Kept: `skill`
      - Counted instead of the content: -
    - Tool: `mcp__platform__request_operation`
      - Kept: `type` (not the `params`, not the free `idempotency_key`)
      - Counted instead of the content: -
    - Tool: `mcp__platform__workvm_exec`
      - Kept: `command` (only the program name, below), `cwd`, `target`, `wait_seconds`, `timeout_seconds`, `sync` (not `stdin`)
      - Counted instead of the content: `command_lines`
    - Tool: other `mcp__platform__*` tools
      - Kept: their IDs, levels, periods, limits, URLs, targets and paths (`PLATFORM_FACTS`); never a typed text, a script, a question or a page's content
      - Counted instead of the content: -
    - Tool: every other tool (other MCP servers, a tool of a later Claude Code)
      - Kept: nothing
      - Counted instead of the content: -

    A kept value is reduced by its key: a path at most 4096 characters, a URL 2048, a command only its program name,
    any other text its first line at most 256; a number, a flag.
    A list only under `allowed_domains`/`blocked_domains`
    of `WebSearch` (at most 20 domains, each its first line); a command given as a list keeps at most the program name
    of its first item, every other key no list - so no list of scripts or other free text travels.
  - `input_summary`: the first path, pattern, URL, query, type, description or command of the facts (≤ 256).
  - `result_summary`: empty for a successful call - its result is the file read, the lines found or a command's output.
    A failed call keeps only what cannot quote output, a file or a page: a built-in file tool (`Read`, `Write`,
    `Edit`, `MultiEdit`, `NotebookEdit`, `NotebookRead`, `Glob`, `Grep`, `LS`, `KillBash`/`KillShell`, `TodoWrite`,
    `AskUserQuestion`, `ExitPlanMode`, `Skill`) the first line of its error (≤ 200 characters, a message of Claude Code
    itself such as "File does not exist."); `Bash` only `Exit code <n>`, since its error is the command's output, or
    the fixed code `refused` for a refusal of Claude Code itself (`<tool_use_error>…`, no command ran: its text may
    carry a hook's message, and a hook may quote the command, so no line of it is kept); a platform tool only
    its error code (`{"error": <code>, "message": …}`: the message of `workvm_output`, `workvm_exec`, `workvm_browse`
    or a browser tool may quote a job's output or a page); `interrupted` for a call without result; nothing for every
    other tool (`Task`/`Agent` - its error is the subagent's text -, `WebFetch`, `WebSearch`, `BashOutput`, unknown
    tools).
  - `result_lines`: the number of lines of the whole result (counted before any cut, none is needed for a count).
    A
    successful `Write`/`Edit`, which the PostToolUse hook and the transcript can both record, counts the lines of the
    `structuredPatch` of its structured response (the hook's `tool_response`, the transcript's `toolUseResult`; 0 for a
    new file), so both records give the same count.
    The field is optional: the reduction of a record of an older guest
    (guest journal, runner) keeps a valid count and otherwise leaves it out, since that record's result text may be
    cut at 64 KiB or be the one-line JSON of a hook's response; the web then shows such an event by its stored text.
  - `refused_by_kernel`: `true` when a failed call of a tool other than `mcp__*` names a refusal of the kernel
    (`EACCES`, `EPERM`, "Permission denied", "Operation not permitted") anywhere in its whole result, taken before
    the text is dropped; left out otherwise.
    A fact, no text: the guest metric `sandbox_denials` (KOR-60, R-10.12)
    counts it, since a failed shell command keeps only its exit code.
    A record of an older guest gets it from its
    result text before that text is reduced; a record journaled before still counts by its text.

  Every kept text is valid UTF-8: a lone surrogate, which a transcript line can carry, becomes `?` (as the 64 KiB cut
  of the assistant text does), so the journal can always encode a record and the batch it is written in.

**Shell commands.**
A command can carry code: a heredoc body, a `python -c` script, `echo … > file`, a pipe.
Owner
rule: no code in any form, no exceptions.
So `Bash` and `mcp__platform__workvm_exec` keep only the **program name** -
the first whitespace-separated word of the command, cut to 64 characters, and only when it is a plain word of
`[A-Za-z0-9._/+-]` (`git`, `npm`, `./scripts/ci.sh`); otherwise (an assignment `A=1 make`, a quoted or substituted
first word) nothing of the command - plus `description`, `command_lines` and the other listed facts.
The arguments,
every further line (a heredoc body) and the command's output, also of a failure, never travel.

**Other kept texts.**
`description` (of `Bash`, `Task`/`Agent`) is the agent's own one-line note of the call, `query`
the search words of `WebSearch`, `pattern` the search pattern of `Glob` and `Grep`, `url` an address; each keeps at
most its first line.
They are what the session asked for, not what a file or a page holds.

**Where it is enforced.** (1) The guest builds its records with the module (`transcript`, `hooks`) and its journal
reduces every `session.tool` and `session.file` record once more before it writes it (`Journal.insert`): whatever a
producer hands in, no content enters the journal. (2) The runner reduces every such record again before it seals the
event (`agent_runner.sessions.journal`): a guest image of before this change, still running in a VM, keeps journaling
contents, which never leave the device; its session goes on.
Such a record whose `input` that guest cut at 64 KiB is no
JSON any more: it keeps no fact at all (`input` `{}`, empty `input_summary`, also no path) - the safe choice, since a
fact cannot be told from content in a cut text.
The reduction is idempotent, so applying it twice changes
nothing. (3) The runner marks such an event with the header `ref` `content-free:1` (signed and part of the AAD); the hub
cannot read a sealed body (ADR-003) and so cannot strip one, but it refuses these kinds without the mark at receipt
with `409 client_outdated` (`agent_hub.events.store.content_free`, `contracts/events/kinds.json` `receipt_ref`): a runner
of before this change sends its events with contents, and the outbox rejects exactly those items while the session and
every other item go on.
No feature switch: the rule applies at once.

**Deploy order: runners before the hub.**
A newer runner and an older hub work together: the older hub's E1 check
takes any `ref` of `[A-Za-z0-9._:/-]{1,200}`, so it stores the marked, reduced events.
An older runner and a newer hub
do not: the hub rejects that runner's `session.tool` and `session.file` items (`client_outdated`) until it is updated,
and its sessions go on without those chat lines.

**Stored events: the frontend shows what the database holds.**
Events stored before this change are not deleted
(E-66); whether old data is removed is the owner's separate decision.
By the owner's decision of 2026-12-15 the class `event-contents-2026-12` removes, by hand, the `session.tool` and `session.file` events stored before 2026-12-14 above 8192 sealed bytes, each leaving a placeholder ([ADR-111](111-bounded-hub-storage.md) addendum 2026-12-15 on event contents).
Readers do not check the `ref` of these kinds, so
they stay readable, and the web shows them as stored (the owner's rule of 2026-12-10 in `CONTRIBUTING.md`, "The
frontend shows what the database holds"): an older `session.file` that holds a
patch shows that patch (behind "Show changes" in the chat, as numbered diff rows in the tab "Claude Code"), an older
`session.tool` its stored input and result text.
Reason: the client shows exactly what the hub's answer holds and
hides or derives nothing of its own; the rule of this addendum governs what is stored from now on, and a new event
holds none of it, so there is nothing to show.

**What is lost for new events.**
The chat shows no diff below a new file change and no text of a new tool's result;
it shows the path, operation and size of a change and the line count of a result (06-web.md §5.2).
The diff of a
change is in git (the pull request of the task); the full conversation stays in the session's transcript.

**Alternatives.**
Stripping at the hub: impossible without the plaintext, which the hub must never have.
A smaller
ciphertext bound per kind: a metadata-only body and a body with a few lines of code are of the same size, so a bound
cannot tell them apart.
Encrypting the contents for the hub: still a copy, which the owner's decision excludes.

## Deviation from DESIGN.md
None.
