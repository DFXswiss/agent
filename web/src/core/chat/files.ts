// Runs of file changes and the cheap item comparison of the chat (06-web.md section 5.2, HOT-05). A checkout, a
// formatter or `npm install` reports one `session.file` per file – thousands in a row. Consecutive `session.file`
// items of one session become one `file-group` item ("483 files changed"); its body lists the file items in order.
// A single file change stays a `session.file` item. The group's key is derived from its first file, so it stays
// stable while the run grows and the row is not mounted anew for every file. The comparison treats the tool groups of
// the tab "Claude Code" (`claude.ts`) the same way.
import type { TimelineItem } from './timeline';

/** The client-side kind of a run of file changes (no event kind: it has no dot, like `countdown`). */
export const FILE_GROUP = 'file-group';
/** The client-side kind of a run of tool calls of the tab "Claude Code" (`claude.ts` `groupTools`). */
export const TOOL_GROUP = 'tool-group';
const FILE = 'session.file';

export interface FileGroupBody {
  /** The `session.file` items of the run, in timeline order (at least two). */
  readonly files: readonly TimelineItem[];
  /** Time of the last file of the run (the span is `at` … `last`). */
  readonly last: number;
}

/**
 * The timeline with every run of two or more consecutive `session.file` items of one session as one group item. A file
 * item `alone` names stays an item of its own and ends a run (the tab "Claude Code" draws an edit as its own change).
 */
export function groupFiles(
  items: readonly TimelineItem[],
  alone: (item: TimelineItem) => boolean = () => false,
): TimelineItem[] {
  const out: TimelineItem[] = [];
  let run: TimelineItem[] = [];
  const close = () => {
    const first = run[0]!;
    if (run.length === 1) out.push(first);
    else {
      const body: FileGroupBody = { files: run, last: run[run.length - 1]!.at };
      out.push({ ...first, key: `g${first.key}`, kind: FILE_GROUP, body });
    }
    run = [];
  };
  for (const item of items) {
    const file = item.kind === FILE && !alone(item);
    if (run.length > 0 && (!file || item.sessionId !== run[0]!.sessionId)) close();
    if (file) run.push(item);
    else out.push(item);
  }
  if (run.length > 0) close();
  return out;
}

const label = (item: TimelineItem): string => (item.subagent === null ? '' : item.subagent.path.join('.'));

/** The items a file group or a tool group holds, else null. */
function members(item: TimelineItem): readonly TimelineItem[] | null {
  if (item.kind === FILE_GROUP) return (item.body as FileGroupBody).files;
  if (item.kind === TOOL_GROUP) return (item.body as { readonly items: readonly TimelineItem[] }).items;
  return null;
}

function sameBody(a: TimelineItem, b: TimelineItem): boolean {
  if (a.body === b.body) return true;
  const left = members(a);
  if (left !== null) {
    const right = members(b)!;
    return left.length === right.length && left.every((member, index) => sameItem(member, right[index]!));
  }
  // system rows and countdowns get a new small body object on every build; events keep the decrypted body object
  return a.source !== 'event' && JSON.stringify(a.body) === JSON.stringify(b.body);
}

/**
 * Whether two builds of an item render the same (memoized chat rows): the timeline is rebuilt on every store update,
 * so the item objects are new while the event bodies are the same objects.
 */
export function sameItem(a: TimelineItem, b: TimelineItem): boolean {
  return (
    a === b ||
    (a.key === b.key &&
      a.kind === b.kind &&
      a.at === b.at &&
      a.seq === b.seq &&
      a.code === b.code &&
      a.author === b.author &&
      a.sessionId === b.sessionId &&
      label(a) === label(b) &&
      sameBody(a, b))
  );
}
