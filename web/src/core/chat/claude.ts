// How Claude Code draws a conversation, as text (KONZEPT E-46, ADR-105 addendum of 2026-12-02): the pure part of the
// tab "Claude Code" – the head of a tool call ("Read(app.py)", "platform - get_operation (MCP)(operation_id: "…")"),
// the lines of its result (a summary such as "Read 12 lines", or the output and the count of the folded lines), a
// unified diff as the numbered rows Claude Code shows below "Update(path)", the runs of tool calls that its normal
// view folds into one line ("Read 1 file, called platform 2 times · 1 failed") and the end of a turn ("Worked for 12s
// · done 21:22"). The reference is Claude Code 2.1.330 (the version of `images/versions.json`), as the pull request of
// this addendum compares it item by item; `web/tests/fixtures/claude-code-look.txt` holds the expected text.
import { isRecord } from '../registry';
import { TOOL_GROUP } from './files';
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

/** The result text of a tool call that ended without a result (`agent_guest/transcript.py` `INTERRUPTED`). */
export const INTERRUPTED = 'interrupted';

/** The lines of `text` without trailing white space; none for an empty text. */
export function textLines(text: string): string[] {
  const trimmed = text.replace(/\s+$/, '');
  return trimmed === '' ? [] : trimmed.split('\n');
}

const COUNT_LINE = /^(?:Found \d+ |No (?:files|matches) found)/;

export type SummaryKey = 'read' | 'files' | 'lines' | 'empty';

export interface ToolResult {
  /** A summary line in Claude Code's words ("Read 12 lines", "Found 3 files", "(No content)"), else null. */
  readonly summary: { readonly key: SummaryKey; readonly count: number } | null;
  /** The output lines; for a failure the first one is shown as "Error: …" unless it says so already. */
  readonly lines: readonly string[];
  readonly error: boolean;
  /** The call ended without a result (Claude Code: "Interrupted · What should Claude do instead?"). */
  readonly interrupted: boolean;
}

/**
 * The result below a tool call as Claude Code's detailed transcript shows it: "Read 12 lines" for `Read`, "Found 3
 * files" and the paths of a file search, "Found 4 lines" and the lines of a content search, the output with "Error: …"
 * for a failure, the output, or "(No content)".
 */
export function toolResult(name: string, result: string, failed: boolean): ToolResult {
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
  if (name === 'Read') return shown({ key: 'read', count: lines.length }, []);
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

/** Claude Code's duration ("0s", "12s", "3m 5s", "1h 2m"). */
export function duration(ms: number): string {
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

/** The tools whose successful call is a file change (`session.file`): Claude Code shows each call on its own. */
export const EDIT_TOOLS: ReadonlySet<string> = new Set(['Edit', 'MultiEdit', 'Write', 'NotebookEdit']);

/** The client-side kind of the end of a turn. */
export const TURN = 'turn';

export interface ToolGroupBody {
  /** The `session.tool` and `session.hook` items of the run, in timeline order (at least one tool). */
  readonly items: readonly TimelineItem[];
}

export interface TurnBody {
  /** From the prompt to the last item of the turn. */
  readonly ms: number;
}

const TOOL = 'session.tool';
const HOOK = 'session.hook';
const PROMPTS: ReadonlySet<string> = new Set(['prompt', 'session.input']);

const toolName = (item: TimelineItem): string =>
  isRecord(item.body) && typeof item.body.name === 'string' ? item.body.name : '';

/** A tool call Claude Code's normal view folds into the summary line of its run. */
const folded = (item: TimelineItem): boolean => item.kind === TOOL && !EDIT_TOOLS.has(toolName(item));

/**
 * The timeline with every run of tool calls and hook decisions of one session that holds at least one folded tool call
 * as one `tool-group` item (Claude Code's normal view: "Read 1 file, searched for 2 patterns · 1 failed"). A file
 * change, an edit tool's own call and every other item end a run. The group's key is derived from its first item.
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
    const joins = (folded(item) || item.kind === HOOK) && (run.length === 0 || item.sessionId === run[0]!.sessionId);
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

const VERBS: Readonly<Record<string, SummaryVerb>> = { Read: 'read', Grep: 'searched', Glob: 'searched', Bash: 'ran' };
const ORDER: readonly SummaryVerb[] = ['read', 'searched', 'called', 'ran'];

/** The summary line of a run of tool calls (Claude Code's normal view). */
export function toolSummary(items: readonly TimelineItem[]): ToolSummary {
  const counts = new Map<string, SummaryPart>();
  let failed = 0;
  for (const item of items) {
    if (!folded(item)) continue;
    const name = toolName(item);
    const verb = VERBS[name] ?? 'called';
    const target = verb === 'called' ? (mcpTool(name)?.server ?? name) : null;
    const id = `${verb} ${target ?? ''}`;
    const known = counts.get(id);
    counts.set(id, { verb, target, count: (known?.count ?? 0) + 1 });
    if (isRecord(item.body) && item.body.is_error === true) failed += 1;
  }
  const parts = [...counts.values()].sort((a, b) => ORDER.indexOf(a.verb) - ORDER.indexOf(b.verb));
  return { parts, failed };
}

/**
 * The timeline with a `turn` item after each finished turn: a prompt and what followed it up to the next prompt, when
 * something followed and the turn is over (a later prompt came, or the main session no longer works).
 */
export function turns(items: readonly TimelineItem[], working: boolean): TimelineItem[] {
  const out: TimelineItem[] = [];
  let prompt: TimelineItem | null = null;
  let last: TimelineItem | null = null;
  const close = () => {
    if (prompt !== null && last !== null) {
      const body: TurnBody = { ms: Math.max(0, last.at - prompt.at) };
      out.push({ ...last, key: `w${prompt.key}`, kind: TURN, source: 'turn', body, subagent: null });
    }
  };
  for (const item of items) {
    if (PROMPTS.has(item.kind)) {
      close();
      prompt = item;
      last = null;
    } else if (prompt !== null && item.source === 'event') last = item;
    out.push(item);
  }
  if (!working) close();
  return out;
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

/** A unified diff (`session.file` `patch`) as the numbered rows Claude Code shows, with the counts of its summary. */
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
