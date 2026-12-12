# ADR-025: Interactive TUI with gateway-based metrics

Status: Accepted (2026-11-21); addendum 2026-12-12 (tool and file events carry no file contents)
Changed 2026-12-02 by [E-52](../KONZEPT.md#e-52): the native terminal view of KONZEPT §6 is no longer read-only by rule. The text below is the decision as it was.

- [KONZEPT](../KONZEPT.md): §6
- Deviates from DESIGN.md: no

## Context
- KONZEPT §6 requires a native Claude Code terminal view (read-only) next to the chat; Spike B ran Claude Code interactively in tmux.
- Spike C recommended `--input-format/--output-format stream-json` for robust injection and metrics (`stream_event` cost, `get_context_usage`), but that mode has no native terminal view.

## Decision
- Sessions run the **interactive TUI** in tmux (ADR-016).
- Metrics come from the **model gateway** (tokens, cost, provider, context per request; ADR-010); chat outputs and tool events from the **transcript JSONL** read by the root control process plus HTTP hooks; file changes from PostToolUse plus a periodic workspace scan.
- Prompt delivery: register the prompt hash, then initial prompt as argv on start; later prompts typed with `tmux send-keys -l` in 40-character chunks when single-line and ≤ 200 characters, otherwise as bracketed paste; Enter with capture-pane verification (≤ 3 retries). The UserPromptSubmit hook accepts only registered hashes (normalising the pasted-content wrapper).

## Consequences
- Native view and metrics without trusting the session.
- TUI automation depends on Claude Code's input behaviour; covered by E2E on every Claude Code upgrade.

## Alternatives considered
stream-json only (no native view), stream-json plus a rendered pseudo-terminal (not native), statusline command for context % (needs an exec exception, Spike B).

## Addendum 2026-12-12: tool and file events carry no file contents
**Owner decision of 2026-12-12, binding, verbatim:** „agent hub soll keine code kopieren speichern, das macht git“. The
hub stores no copy of code or of file contents, in no form, also not encrypted. Measured on the production hub the
same day: the events of kind `session.tool` held 6.5 GB (input and result up to 64 KiB each, among them every file a
session read, wrote or searched), those of kind `session.file` 311 MB (the patches of file writes and edits, up to
64 KiB). This addendum changes what the tool and file events of this ADR carry; checkpoints are the subject of the
companion change for ADR-072 and ADR-111 §1.

**What a record carries.** One module defines it, `src/agent_guest/contentfree.py`, and every layer applies it:

- `session.file`: `{path, op, sha256, size}` (a deletion with `null` digest and size), or the summary of many files
  `{path, op: "summary", files, deleted, bytes, paths, reason}`. No patch. The workspace scanner computes none and keeps
  no file contents in memory (its known state is mtime, size and digest per file; the 32 MiB text cache of HOT-55
  existed only for the patches and is gone).
- `session.tool`: `tool_use_id`, `name`, `is_error`, `duration_ms` and
  - `input`: the JSON text of the input's *facts*, by an **allow-list per tool** - a tool not on the list keeps no fact
    at all, so an unknown tool stores no free content:

    | Tool | Kept | Counted instead of the content |
    |---|---|---|
    | `Read` | `file_path`, `offset`, `limit`, `pages` | - |
    | `Write` | `file_path` | `content_lines` |
    | `Edit` | `file_path`, `replace_all` | `old_lines`, `new_lines` |
    | `MultiEdit` | `file_path` | `edits` |
    | `NotebookEdit` / `NotebookRead` | `notebook_path`, `cell_id`, `cell_type`, `edit_mode` / `notebook_path`, `cell_id` | `source_lines` |
    | `Glob` | `pattern`, `path` | - |
    | `Grep` | `pattern`, `path`, `glob`, `type`, `output_mode`, `-i`, `-n`, `-A`, `-B`, `-C`, `context`, `multiline`, `head_limit`, `offset` | - |
    | `LS` | `path` | - |
    | `Bash` | `command` (first line, ≤ 200 characters), `description`, `timeout`, `run_in_background` | `command_lines` |
    | `BashOutput`, `KillBash`/`KillShell` | `bash_id` / `shell_id` | - |
    | `WebFetch` | `url` (not the prompt) | - |
    | `WebSearch` | `query`, `allowed_domains`, `blocked_domains` | - |
    | `Task`/`Agent` | `description`, `subagent_type` (not the prompt) | - |
    | `TodoWrite`, `AskUserQuestion` | - | `todos`, `questions` |
    | `ExitPlanMode` | - | - |
    | `Skill` | `skill` | - |
    | `mcp__platform__request_operation` | `type`, `idempotency_key` (not the `params`) | - |
    | `mcp__platform__workvm_exec` | `command` (first line, ≤ 200 characters), `cwd`, `target`, `wait_seconds`, `timeout_seconds`, `sync` (not `stdin`) | `command_lines` |
    | other `mcp__platform__*` tools | their IDs, levels, periods, limits, URLs, targets and paths (`PLATFORM_FACTS`); never a typed text, a script, a question or a page's content | - |
    | every other tool (other MCP servers, a tool of a later Claude Code) | nothing | - |

    A kept value is reduced by its key: a path at most 4096 characters, a URL 2048, a command its first line at most
    200, any other text its first line at most 256; a number, a flag, a list of at most 20 short texts.
  - `input_summary`: the first path, pattern, URL, query, type, description or command of the facts (≤ 256).
  - `result_summary`: empty for a successful call - its result is the file read, the lines found or a command's output.
    For a failed call of a listed tool the first line of the error (≤ 200 characters); for a shell command (`Bash`,
    `mcp__platform__workvm_exec`) only `Exit code <n>`, since its error is the command's output (or the first line of
    a refusal of Claude Code itself, `<tool_use_error>…`, when no command ran); `interrupted` for a call without
    result; nothing for a tool not on the list.
  - `result_lines`: the number of lines of the result.

**Shell commands.** A command can carry code: a heredoc body, a `python -c` script, `echo … > file`. The record keeps
the first line of the command, at most 200 characters, and the number of its lines: the body of a heredoc (it starts on
the second line) and every line after the first never travel; a one-line command keeps at most 200 characters of it.
The command's output is never kept, not even of a failure.

**Where it is enforced.** (1) The guest builds its records with the module (`transcript`, `hooks`) and its journal
reduces every `session.tool` and `session.file` record once more before it writes it (`Journal.insert`): whatever a
producer hands in, no content enters the journal. (2) The runner reduces every such record again before it seals the
event (`agent_runner.sessions.journal`): a guest image of before this change, still running in a VM, keeps journaling
contents, which never leave the device; its session goes on. The reduction is idempotent, so applying it twice changes
nothing. (3) The runner marks such an event with the header `ref` `content-free:1` (signed and part of the AAD); the hub
cannot read a sealed body (ADR-003) and so cannot strip one, but it refuses these kinds without the mark at receipt
with `409 client_outdated` (`agent_hub.events.store.content_free`, `contracts/events/kinds.json` `receipt_ref`): a runner
of before this change sends its events with contents, and the outbox rejects exactly those items while the session and
every other item go on. No feature switch: the rule applies at once.

**Stored events** are not deleted (E-66). Readers do not check the `ref` of these kinds, so the events stored before
stay readable; the web draws an older `session.file` without its patch and shows an older tool result as it is.

**What is lost.** The chat no longer shows a diff below a file change or the text of a tool's result; it shows the
path, operation and size of a change and the line count of a result (06-web.md §5.2). The diff of a change is in git
(the pull request of the task); the full conversation stays in the session's transcript.

**Alternatives.** Stripping at the hub: impossible without the plaintext, which the hub must never have. A smaller
ciphertext bound per kind: a metadata-only body and a body with a few lines of code are of the same size, so a bound
cannot tell them apart. Encrypting the contents for the hub: still a copy, which the owner's decision excludes.

## Deviation from DESIGN.md
None.
