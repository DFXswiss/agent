// How Claude Code draws a conversation, as text (KONZEPT E-46, ADR-105 addendum of 2026-12-02): the pure part of the
// tab "Claude Code" – the head of a tool call ("Read(app.py)", "platform - get_operation (MCP)(operation_id: "…")"),
// the lines of its result (a summary such as "Read 12 lines", or the output and the count of the folded lines), the
// pairing of an edit call with its file change, the numbered rows of the unified diff an event stored before
// 2026-12-12 holds (a new event carries no patch, ADR-025 addendum), the runs of tool calls that its normal
// view folds into one line ("Read 1 file, called platform 2 times · 1 failed") and the end of a turn ("Worked for 12s
// · done 21:22"). The reference is Claude Code 2.1.330 (the pin of `images/versions.json` when the look was taken),
// as the pull request of this addendum compares it item by item; `web/tests/ui/claude-code-look.txt` holds the
// expected text.
import { isRecord } from '../registry';
import { FILE_GROUP, type FileGroupBody, TOOL_GROUP } from './files';
import type { TimelineItem } from './timeline';

export { TOOL_GROUP } from './files';

/** The working directory of a platform session (`/srv/sessions/<session>/work/`): Claude Code shows paths below it relative. */
const SESSION_WORK = /^\/srv\/sessions\/[^/]+\/work\//;

/** `path` as Claude Code shows it: relative to the session's working directory, else unchanged. */
export const shortPath = (path: string): string => path.replace(SESSION_WORK, '');

/** The tool names Claude Code shows under another name. */
const SHOWN_NAMES: Readonly<Record<string, string>> = {
  Edit: 'Update',
  MultiEdit: 'Update',
  Grep: 'Search',
  Glob: 'Search',
  WebFetch: 'Fetch',
  WebSearch: 'Web Search',
};

/** The input keys whose value is the tool call's whole argument (Claude Code shows it bare). */
const BARE_KEYS: Readonly<Record<string, string>> = {
  Read: 'file_path',
  Write: 'file_path',
  Edit: 'file_path',
  MultiEdit: 'file_path',
  NotebookEdit: 'notebook_path',
  Bash: 'command',
  Task: 'description',
  Agent: 'description',
  WebFetch: 'url',
};

/** Keys whose value is a path (shown relative). */
const PATH_KEYS: ReadonlySet<string> = new Set(['file_path', 'notebook_path', 'path']);

/** `mcp__<server>__<tool>` split into server and tool, else null. */
export function mcpTool(name: string): { readonly server: string; readonly tool: string } | null {
  const match = /^mcp__([^_]+(?:_[^_]+)*?)__(.+)$/.exec(name);
  return match === null ? null : { server: match[1]!, tool: match[2]! };
}

/** The input of a tool call as an object (the event holds it as JSON text, maybe cut), else null. */
export function parseInput(input: string): Readonly<Record<string, unknown>> | null {
  try {
    const value: unknown = JSON.parse(input);
    return typeof value === 'object' && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

/** One value of the argument list: a path relative, a string quoted, everything else as JSON. */
function argument(key: string, value: unknown): string {
  if (typeof value === 'string') return JSON.stringify(PATH_KEYS.has(key) ? shortPath(value) : value);
  return JSON.stringify(value);
}

/** The first line of `text`, with "…" when there was more. */
const firstLine = (text: string): string => {
  const end = text.indexOf('\n');
  return end === -1 ? text : `${text.slice(0, end)}…`;
};

export interface ToolHead {
  /** The name Claude Code shows in bold ("Read", "Update", "platform - add (MCP)"). */
  readonly name: string;
  /** The argument list between the parentheses ("app.py", `pattern: "x", path: "src"`), empty without input. */
  readonly args: string;
}

/**
 * The head line of a tool call: `name(args)`. The input is the event's JSON text; when it does not parse (cut at 64
 * KiB) the event's short summary stands in for the arguments.
 */
export function toolHead(name: string, input: string, summary: string): ToolHead {
  const mcp = mcpTool(name);
  const shown = mcp === null ? (SHOWN_NAMES[name] ?? name) : `${mcp.server} - ${mcp.tool} (MCP)`;
  const values = parseInput(input);
  if (values === null) return { name: shown, args: shortPath(summary) };
  const bare = mcp === null ? BARE_KEYS[name] : undefined;
  if (bare !== undefined && typeof values[bare] === 'string') {
    const value = values[bare] as string;
    return { name: shown, args: PATH_KEYS.has(bare) ? shortPath(value) : firstLine(value) };
  }
  const args = Object.entries(values)
    .map(([key, value]) => `${key}: ${argument(key, value)}`)
    .join(', ');
  return { name: shown, args };
}

/** The line count of the result of a `session.tool` event (`result_lines`; the event keeps no result text since the
 * owner's decision of 2026-12-12), else null: an event stored before, or no valid count. */
export function resultLines(body: unknown): number | null {
  if (!isRecord(body)) return null;
  const count = body.result_lines;
  return typeof count === 'number' && Number.isSafeInteger(count) && count >= 0 ? count : null;
}

/** The result text of a tool call that ended without a result (`agent_guest/transcript.py` `INTERRUPTED`). */
export const INTERRUPTED = 'interrupted';

/** The lines of `text` without trailing white space; none for an empty text. */
export function textLines(text: string): string[] {
  const trimmed = text.replace(/\s+$/, '');
  return trimmed === '' ? [] : trimmed.split('\n');
}

const COUNT_LINE = /^(?:Found \d+ |No (?:files|matches) found)/;

export type SummaryKey = 'read' | 'files' | 'lines' | 'output' | 'empty';

export interface ToolResult {
  /** A summary line in Claude Code's words ("Read 12 lines", "Found 3 files", "12 lines of output", "(No content)"),
   * else null. */
  readonly summary: { readonly key: SummaryKey; readonly count: number } | null;
  /** The output lines; for a failure the first one is shown as "Error: …" unless it says so already. */
  readonly lines: readonly string[];
  readonly error: boolean;
  /** The call ended without a result (Claude Code: "Interrupted · What should Claude do instead?"). */
  readonly interrupted: boolean;
}

/** The tools whose successful call is a file change (`session.file`): Claude Code shows each call on its own. */
export const EDIT_TOOLS: ReadonlySet<string> = new Set(['Edit', 'MultiEdit', 'Write', 'NotebookEdit']);

/**
 * The result below a tool call as Claude Code's detailed transcript shows it: "Read 12 lines" for `Read`, "Found 3
 * files" and the paths of a file search, "Found 4 lines" and the lines of a content search, the output with "Error: …"
 * for a failure, the output, or "(No content)". A successful edit tool shows nothing below its head: its change is
 * the file item. Since the owner's decision of 2026-12-12 (ADR-025 addendum) an event keeps no result text of a
 * successful call, only its line count (`result_lines`, `count`): "Read 12 lines" for `Read`, "12 lines of output"
 * for every other tool. An event stored before (without `result_lines`) still shows its text as before.
 */
export function toolResult(name: string, result: string, failed: boolean, count: number | null = null): ToolResult {
  const lines = textLines(result);
  const shown = (summary: ToolResult['summary'], out: readonly string[] = lines): ToolResult => ({
    summary,
    lines: out,
    error: false,
    interrupted: false,
  });
  if (failed)
    return {
      summary: null,
      lines: lines.length === 0 ? [''] : lines,
      error: true,
      interrupted: result === INTERRUPTED,
    };
  if (name === 'Read') return shown({ key: 'read', count: count ?? lines.length }, []);
  if (EDIT_TOOLS.has(name)) return shown(null, []);
  if (count !== null) return shown(count === 0 ? { key: 'empty', count: 0 } : { key: 'output', count }, []);
  const counted = lines.length > 0 && COUNT_LINE.test(lines[0]!);
  if (name === 'Glob' && !counted) return shown({ key: 'files', count: lines.length });
  if (name === 'Grep' && lines.length > 0 && !counted) return shown({ key: 'lines', count: lines.length });
  return lines.length === 0 ? shown({ key: 'empty', count: 0 }) : shown(null);
}

/** Claude Code's name of a model ("claude-opus-5-5" → "Opus 5.5"); another model keeps its ID. */
export function modelName(id: string): string {
  const match = /^claude-([a-z]+)-(\d+)-(\d+)$/.exec(id);
  if (match === null) return id;
  return `${match[1]!.charAt(0).toUpperCase()}${match[1]!.slice(1)} ${match[2]}.${match[3]}`;
}

/** A model in words: the `label` the hub names with it from its model catalog, the same for every provider, else (an
 *  older hub, a model without an entry) `modelName`. */
export const labelledModel = (id: string, label: unknown): string =>
  typeof label === 'string' && label !== '' ? label : modelName(id);

/** The model of a row in words (`labelledModel`), `none` for a row without one. */
export const rowModel = (
  row: { readonly modelId: string | null; readonly modelLabel?: unknown },
  none: string,
): string => (row.modelId === null ? none : labelledModel(row.modelId, row.modelLabel));

/** Claude Code's duration ("0s", "12s", "3m 5s", "1h 2m"). */
export function duration(ms: number): string {
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

/** The client-side kind of the end of a turn. */
export const TURN = 'turn';

export interface ToolGroupBody {
  /** The `session.tool` and `session.hook` items of the run, in timeline order (at least one tool). */
  readonly items: readonly TimelineItem[];
}

export interface TurnBody {
  /** From the turn's start (its prompt, or the end of the turn it waited for) to the end of its last own work. */
  readonly ms: number;
}

const TOOL = 'session.tool';
const HOOK = 'session.hook';
const FILE = 'session.file';
const PROMPTS: ReadonlySet<string> = new Set(['prompt', 'session.input']);

const toolName = (item: TimelineItem): string =>
  isRecord(item.body) && typeof item.body.name === 'string' ? item.body.name : '';

const VERBS: Readonly<Record<string, SummaryVerb>> = { Read: 'read', Grep: 'searched', Glob: 'searched', Bash: 'ran' };

/**
 * A tool call Claude Code's normal view folds into the summary line of its run: reading, searching, a shell command
 * and the calls of an MCP server. Every other tool (an edit, `Agent`/`Task`, `TodoWrite`, `WebFetch`, …) is drawn on
 * its own as `● Name(args)`, as Claude Code draws it.
 */
const folded = (item: TimelineItem): boolean => {
  if (item.kind !== TOOL) return false;
  const name = toolName(item);
  return VERBS[name] !== undefined || mcpTool(name) !== null;
};

/** The workspace-relative path an edit tool call changed ("./" and the session's working directory left out). */
function editedPath(item: TimelineItem): string | null {
  if (!isRecord(item.body) || item.body.is_error === true || !EDIT_TOOLS.has(toolName(item))) return null;
  const values = typeof item.body.input === 'string' ? parseInput(item.body.input) : null;
  const path = values?.file_path ?? values?.notebook_path;
  return typeof path === 'string' ? shortPath(path).replace(/^\.\//, '') : null;
}

/** The paths a `session.file` item names: its `path` and, for a record of several files, its `paths`. */
function filePaths(item: TimelineItem): string[] {
  if (item.kind !== FILE || !isRecord(item.body)) return [];
  const paths = Array.isArray(item.body.paths) ? item.body.paths.filter((path) => typeof path === 'string') : [];
  return typeof item.body.path === 'string' ? [item.body.path, ...paths] : paths;
}

/** What the guest writes right after an edit call or its scanner just before it: file items and hook records. */
const SCANNER_BATCH: ReadonlySet<string> = new Set([FILE, HOOK]);

interface EditPairs {
  /** Keys of the edit tool calls that have their file item. */
  readonly calls: ReadonlySet<string>;
  /** Keys of the file items that are the change of an edit tool call. */
  readonly files: ReadonlySet<string>;
}

/**
 * Pairs each successful edit tool call with its own `session.file` item: the guest journals such a call twice, as
 * `session.tool` (the PostToolUse hook, `agent_guest/hooks.py` `_written`) and right after it as `session.file`
 * (`hook_addons/file_changes.py`), unless its scanner reported the change just before. So the call takes the first
 * unpaired file item of the same session naming its path in the unbroken run of file items and hook records of its
 * session directly after it, else the nearest one in such a run directly before it (the scanner's batch); the items of
 * other sessions in between (a platform subagent working at the same time) are passed over. A checkout's or
 * formatter's file item, which a prompt or the session's own tool call, operation or answer separates from the edit,
 * is never taken, also while the call's own file item has not arrived yet.
 */
function editPairs(items: readonly TimelineItem[]): EditPairs {
  const calls = new Set<string>();
  const files = new Set<string>();
  const taken = new Set<number>();
  const names = (index: number, session: string, path: string): boolean => {
    const item = items[index]!;
    return !taken.has(index) && (item.sessionId ?? '') === session && filePaths(item).includes(path);
  };
  // another session's own item (not a prompt): a subagent's event journaled between the call and its file item
  const elsewhere = (item: TimelineItem, session: string): boolean =>
    !PROMPTS.has(item.kind) && item.sessionId !== null && item.sessionId !== session;
  // the nearest file item naming the path in the run of file items and hook records of the session from `from` on,
  // walking by `step` (1: after the call, -1: before it)
  const nearest = (from: number, step: 1 | -1, session: string, path: string): number | null => {
    for (let index = from; index >= 0 && index < items.length; index += step) {
      const item = items[index]!;
      if (elsewhere(item, session)) continue;
      if (!SCANNER_BATCH.has(item.kind)) return null;
      if (names(index, session, path)) return index;
    }
    return null;
  };
  items.forEach((item, index) => {
    const path = editedPath(item);
    if (path === null) return;
    const session = item.sessionId ?? '';
    const file = nearest(index + 1, 1, session, path) ?? nearest(index - 1, -1, session, path);
    if (file === null) return;
    taken.add(file);
    calls.add(item.key);
    files.add(items[file]!.key);
  });
  return { calls, files };
}

/**
 * The timeline without the successful edit tool calls that have their file item (`editPairs`): Claude Code draws an
 * edit once, as `● Update(path)`. A call without one (a path outside the workspace) stays a tool call.
 */
export function withoutFileCalls(items: readonly TimelineItem[]): TimelineItem[] {
  const { calls } = editPairs(items);
  return items.filter((item) => !calls.has(item.key));
}

/**
 * The keys of the `session.file` items that are the change of an edit tool call (`editPairs`): Claude Code draws every
 * edit as `● Update(path)`, so such an item is never folded into a run of file changes (`groupFiles`
 * `alone`), also when two edits follow without text between them. A checkout's or formatter's file item of the same
 * path elsewhere in the conversation stays in its run.
 */
export function editedFiles(items: readonly TimelineItem[]): ReadonlySet<string> {
  return editPairs(items).files;
}

/** The most items of one run: a longer run continues in the next group, so an opened run stays a short list. */
export const RUN_MAX = 50;

/**
 * The timeline with every run of tool calls and hook decisions of one session that holds at least one folded tool call
 * as one `tool-group` item (Claude Code's normal view: "Read 1 file, searched for 2 patterns · 1 failed"). A file
 * change, a tool call drawn on its own and every other item end a run, and so does its `RUN_MAX`th item. The group's
 * key is derived from its first item.
 */
export function groupTools(items: readonly TimelineItem[]): TimelineItem[] {
  const out: TimelineItem[] = [];
  let run: TimelineItem[] = [];
  const close = () => {
    if (run.some(folded)) {
      const first = run[0]!;
      const body: ToolGroupBody = { items: run };
      out.push({ ...first, key: `t${first.key}`, kind: TOOL_GROUP, body });
    } else out.push(...run);
    run = [];
  };
  for (const item of items) {
    const joins =
      (folded(item) || item.kind === HOOK) &&
      (run.length === 0 || (item.sessionId === run[0]!.sessionId && run.length < RUN_MAX));
    if (!joins && run.length > 0) close();
    if (folded(item) || item.kind === HOOK) run.push(item);
    else out.push(item);
  }
  if (run.length > 0) close();
  return out;
}

export type SummaryVerb = 'read' | 'searched' | 'called' | 'ran';

export interface SummaryPart {
  readonly verb: SummaryVerb;
  readonly count: number;
  /** The MCP server or the tool of a `called` part. */
  readonly target: string | null;
}

export interface ToolSummary {
  /** In Claude Code's order: read, searched, called (per server or tool, first call first), ran. */
  readonly parts: readonly SummaryPart[];
  readonly failed: number;
}

const ORDER: readonly SummaryVerb[] = ['read', 'searched', 'called', 'ran'];

/** The summary line of a run of tool calls (Claude Code's normal view). */
export function toolSummary(items: readonly TimelineItem[]): ToolSummary {
  const counts = new Map<string, SummaryPart>();
  let failed = 0;
  for (const item of items) {
    if (!folded(item)) continue;
    const name = toolName(item);
    const verb = VERBS[name] ?? 'called';
    // a folded call that is not read, search or shell is an MCP server's (`folded`)
    const target = verb === 'called' ? mcpTool(name)!.server : null;
    const id = `${verb} ${target ?? ''}`;
    const known = counts.get(id);
    counts.set(id, { verb, target, count: (known?.count ?? 0) + 1 });
    if (isRecord(item.body) && item.body.is_error === true) failed += 1;
  }
  const parts = [...counts.values()].sort((a, b) => ORDER.indexOf(a.verb) - ORDER.indexOf(b.verb));
  return { parts, failed };
}

/** The items of a session's own work in a turn: what Claude Code itself writes (answers, tool calls, file changes). */
const WORK: ReadonlySet<string> = new Set(['session.output', TOOL, HOOK, FILE, TOOL_GROUP, FILE_GROUP]);

/**
 * When `item` of the main session's own work ended (a group: its last member), else null: a platform event, or the
 * work of a platform subagent, which runs on as a session of its own after the main session's turn.
 */
function workEnd(item: TimelineItem): number | null {
  if (item.source !== 'event' || item.subagent !== null || !WORK.has(item.kind)) return null;
  if (item.kind === TOOL_GROUP) return Math.max(...(item.body as ToolGroupBody).items.map((member) => member.at));
  if (item.kind === FILE_GROUP) return (item.body as FileGroupBody).last;
  return item.at;
}

interface AnswerTurn {
  readonly session: string;
  readonly turn: number;
}

/**
 * Claude Code's own turn of an answer of a main session (`session.output` `turn`: the guest counts the transcript's
 * prompts, `agent_guest/transcript.py`), else null.
 */
function answerTurn(item: TimelineItem): AnswerTurn | null {
  if (item.kind !== 'session.output' || item.subagent !== null || item.source !== 'event') return null;
  const turn = isRecord(item.body) ? item.body.turn : undefined;
  return typeof turn === 'number' ? { session: item.sessionId ?? '', turn } : null;
}

const isPrompt = (item: TimelineItem, withdrawn: ReadonlySet<string>): boolean =>
  PROMPTS.has(item.kind) && (item.eventId === undefined || !withdrawn.has(item.eventId));

/**
 * The timeline with every prompt that stands between two answers of the same turn of Claude Code (`session.output`
 * `turn`) moved right after the last answer of that turn, where Claude Code shows a queued message once it is sent:
 * such a prompt was written while the turn ran, since a prompt that started a turn is followed by answers of a later
 * one. Every other prompt stays where it was written – also one written during a turn before that turn's first answer,
 * which the timeline cannot tell from the turn's own prompt (a failed start's retry, a refused prompt and paging make
 * counting prompts unreliable). A withdrawn prompt (`withdrawn`, event IDs) stays where it was written. Without turn
 * numbers nothing moves; a second pass changes nothing.
 */
export function deliveredOrder(
  items: readonly TimelineItem[],
  withdrawn: ReadonlySet<string> = new Set(),
): TimelineItem[] {
  const key = (answer: AnswerTurn): string => `${answer.session} ${answer.turn}`;
  const lastAnswer = new Map<string, number>();
  const nextAnswer: (string | null)[] = new Array<string | null>(items.length).fill(null);
  let following: string | null = null;
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const answer = answerTurn(items[index]!);
    if (answer !== null && !lastAnswer.has(key(answer))) lastAnswer.set(key(answer), index);
    nextAnswer[index] = following;
    if (answer !== null) following = key(answer);
  }
  const out: TimelineItem[] = [];
  const moved = new Map<number, TimelineItem[]>();
  let previous: string | null = null;
  items.forEach((item, index) => {
    const answer = answerTurn(item);
    if (answer !== null) previous = key(answer);
    const next = nextAnswer[index]!;
    if (isPrompt(item, withdrawn) && previous !== null && previous === next) {
      const until = lastAnswer.get(next)!;
      moved.set(until, [...(moved.get(until) ?? []), item]);
    } else out.push(item, ...(moved.get(index) ?? []));
  });
  return out;
}

interface TurnWalk {
  readonly out: TimelineItem[];
  /** When the last turn began: its prompt, or the end of the turn before when it was written earlier; null: none. */
  readonly since: number | null;
}

/** The turns of `items` (`turns`); `withdrawn` are event IDs of withdrawn prompts, which start no turn. */
function walkTurns(items: readonly TimelineItem[], working: boolean, withdrawn: ReadonlySet<string>): TurnWalk {
  const out: TimelineItem[] = [];
  let prompt: TimelineItem | null = null;
  let start = 0;
  let last: TimelineItem | null = null;
  let index = 0;
  let end = 0;
  const close = () => {
    if (prompt === null || last === null) return;
    const body: TurnBody = { ms: Math.max(0, end - start) };
    const line: TimelineItem = {
      key: `w${prompt.key}`,
      kind: TURN,
      source: 'turn',
      at: end,
      seq: last.seq,
      sessionId: last.sessionId,
      author: null,
      body,
      code: null,
      subagent: null,
    };
    out.splice(index + 1, 0, line);
  };
  for (const item of items) {
    out.push(item);
    if (isPrompt(item, withdrawn)) {
      close();
      // a prompt written while the turn before still ran waited for its end
      start = last === null ? item.at : Math.max(item.at, end);
      prompt = item;
      last = null;
      continue;
    }
    const ended = prompt === null ? null : workEnd(item);
    if (ended !== null) {
      last = item;
      index = out.length - 1;
      end = ended;
    }
  }
  if (!working) close();
  return { out, since: prompt === null ? null : start };
}

/**
 * The timeline with a `turn` item after each finished turn (a later prompt came, or the main session no longer works),
 * as Claude Code ends a turn with "✻ Worked for … · done …": from its prompt to the end of the main session's last own
 * work in it, drawn right after that work. `items` are in the order Claude Code shows them (`deliveredOrder`): a
 * prompt that waited for the turn before counts from that turn's end; a withdrawn prompt (`withdrawn`, event IDs)
 * starts no turn. Platform events that come later (a work VM or browser stopped for idleness, a late operation result)
 * and a platform subagent's work neither lengthen the turn nor move its line; a turn without own work gets none.
 */
export function turns(
  items: readonly TimelineItem[],
  working: boolean,
  withdrawn: ReadonlySet<string> = new Set(),
): TimelineItem[] {
  return walkTurns(items, working, withdrawn).out;
}

/** When the running turn of the timeline `items` began (`deliveredOrder`, `turns`), for the spinner; null: no prompt. */
export function turnSince(items: readonly TimelineItem[], withdrawn: ReadonlySet<string> = new Set()): number | null {
  return walkTurns(deliveredOrder(items, withdrawn), true, withdrawn).since;
}

export type DiffKind = 'add' | 'remove' | 'context' | 'gap';

export interface DiffRow {
  readonly kind: DiffKind;
  /** The line number in the new file (removed lines: in the old file); null for a gap between hunks. */
  readonly number: number | null;
  readonly text: string;
}

export interface Diff {
  readonly rows: readonly DiffRow[];
  readonly added: number;
  readonly removed: number;
}

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

/** A unified diff (the `patch` of a `session.file` stored before 2026-12-12; a new event has none) as the numbered rows
 * Claude Code shows, with the counts of its summary. */
export function diffRows(patch: string): Diff {
  const rows: DiffRow[] = [];
  let added = 0;
  let removed = 0;
  let old = 0;
  let next = 0;
  let hunks = 0;
  for (const line of patch.split('\n')) {
    const hunk = HUNK.exec(line);
    if (hunk !== null) {
      if (hunks > 0) rows.push({ kind: 'gap', number: null, text: '...' });
      hunks += 1;
      old = Number(hunk[1]);
      next = Number(hunk[2]);
    } else if (hunks === 0 || line.startsWith('\\')) {
      // the file header (--- a/…, +++ b/…) and "\ No newline at end of file"
    } else if (line.startsWith('+')) {
      rows.push({ kind: 'add', number: next++, text: line.slice(1) });
      added += 1;
    } else if (line.startsWith('-')) {
      rows.push({ kind: 'remove', number: old++, text: line.slice(1) });
      removed += 1;
    } else if (line.startsWith(' ')) {
      rows.push({ kind: 'context', number: next++, text: line.slice(1) });
      old += 1;
    }
  }
  return { rows, added, removed };
}
