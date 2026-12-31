// Watchers and mentions of a task in the web client (ADR-906 section 9; the hub of WM-16a, the page of WM-17).
//
// - **Watching** is the reader's `watching` of the per-reader object (`core/work/reader.ts`): the button shows the
//   hub's answer, never the click. `PUT` / `DELETE /v1/tasks/{task}/watch` watch and stop watching (`task:read`, the
//   caller's own watch); `POST /v1/tasks/{task}/watchers` adds another person (`task:write`).
// - **The list** is the hub's (`GET /v1/tasks/{task}/watchers`): people only, by ID, with the hub's `total` - the
//   client counts nothing (invariant 7). The hub lists a watcher only while that person reads the task (invariant 2).
// - **Whom a person may name** (the watcher picker and the mention picker): the active people of the organization's
//   verified log who read the task's workgroup (`OrgState.wgAccess`), without the writer: a person watches by the
//   button "Watch", and the hub never tells the acting person of a mention. A support person is no person of the log
//   and is never offered (invariant 16); a person the client offers by mistake is answered by the hub as `skipped` /
//   `request_invalid` and is told nothing.
// - **What the hub answers a mention**: `mentioned`, the named people who read the task - stored, watching from then on
//   and told unless their preference is off -, and `skipped`, those who do not read it. The page says "Mentioned" and
//   "Not mentioned", never that a person was told.
// - **A mention** stands in the sealed text as `@[<name>](user:<user id>)`, the form both clients read; the writing
//   client names the people to the hub in IDs after it stored the text (`POST /v1/tasks/{task}/mentions`).
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { type OrgState, USER } from '../log/state';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

/** `watch_source` of the contracts. */
export const WATCH_SOURCES = ['manual', 'creator', 'assignee', 'mention', 'rule'] as const;
export type WatchSource = (typeof WATCH_SOURCES)[number];

/** `task_watcher` of the contracts. */
export interface Watcher {
  readonly user_id: string;
  readonly since: string;
  readonly source: WatchSource;
}

/** The hub's bound of open watches per task (invariant 8) and of a page of the list. */
export const WATCHERS_MAX = 200;
/** How many watchers the task page names (calm pages C3): the full list is its sub-page. */
export const WATCHERS_SHOWN = 5;
/** The most people one mention names (`task-mentions-post.request.json`). */
export const MENTION_MAX = 20;

/** A page of the watcher list. */
export interface WatcherPage {
  readonly watchers: readonly Watcher[];
  readonly next: string | null;
  readonly total: number;
}

function isWatcher(value: unknown): value is Watcher {
  return (
    isRecord(value) &&
    typeof value.user_id === 'string' &&
    value.user_id !== '' &&
    typeof value.since === 'string' &&
    (WATCH_SOURCES as readonly unknown[]).includes(value.source)
  );
}

/** A page of `GET /v1/tasks/{task}/watchers` in its form, else null. */
export function parseWatcherPage(body: unknown): WatcherPage | null {
  if (!isRecord(body) || !Array.isArray(body.watchers) || body.watchers.length > WATCHERS_MAX) return null;
  if (!body.watchers.every(isWatcher)) return null;
  if (!(body.next_before === null || typeof body.next_before === 'string')) return null;
  if (!Number.isSafeInteger(body.total) || (body.total as number) < 0) return null;
  return { watchers: body.watchers, next: body.next_before, total: body.total as number };
}

/** Reads a page of the watchers of `task`; with `view` in its order, where the hub takes one (`core/lists/view.ts`). */
export async function loadWatchers(
  context: Pick<TasksContext, 'client'>,
  task: string,
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<WatcherPage & { readonly viewed?: boolean }> {
  return readViewed(context.client, `watchers ${task}`, view, before, async (asked) => {
    const order = asked !== null && { sort: asked.sort };
    const query = new URLSearchParams({ limit: String(limit), ...order, ...(before !== null && { before }) });
    const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/watchers?${query}`);
    const page = parseWatcherPage(body);
    if (page === null) throw new HubError('unavailable', 200);
    return page;
  });
}

/** Watches (`on`) or stops watching `task`; returns the hub's `watching`, which must be what was asked. */
export async function setWatching(context: Pick<TasksContext, 'client'>, task: string, on: boolean): Promise<boolean> {
  const answer = await context.client.request(on ? 'PUT' : 'DELETE', `/v1/tasks/${encodeURIComponent(task)}/watch`, {
    ...(on && { body: {} }),
  });
  if (!isRecord(answer) || answer.task_id !== task || answer.watching !== on) throw new HubError('unavailable', 200);
  return on;
}

/** Makes `user` watch `task` (a writer's act). */
export async function addWatcher(context: Pick<TasksContext, 'client'>, task: string, user: string): Promise<void> {
  const answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(task)}/watchers`, {
    body: { user_id: user },
  });
  if (!isRecord(answer) || answer.user_id !== user || answer.watching !== true) throw new HubError('unavailable', 200);
}

/** The people the writer `me` may name for a task of workgroup `wg` (module comment), by ID in a stable order. */
export function nameable(state: OrgState | null, wg: string, me: string | null): string[] {
  if (state === null) return [];
  return [...state.principals.values()]
    .filter((principal) => principal.kind === USER && state.member(principal.id) !== null && principal.id !== me)
    .filter((principal) => state.wgAccess(principal.id, wg) !== null)
    .map((principal) => principal.id)
    .sort();
}

/** `users` with their shown names, ordered by the name and then the ID (a stable order for two people of one name). */
export function byName(
  users: readonly string[],
  name: (user: string) => string,
): { readonly user: string; readonly name: string }[] {
  return users
    .map((user) => ({ user, name: name(user) }))
    .sort((a, b) => a.name.localeCompare(b.name) || Number(a.user > b.user) - Number(a.user < b.user));
}

// --- mentions ---

/** A mention in a sealed text: `@[<name>](user:<user id>)`. A name holds no `]`, no line break. */
export const MENTION_RE = /@\[([^\]\n\r]{1,100})\]\(user:([0-9a-f-]{36})\)/g;

/** The text of a mention of `user` named `name` (a `]` or a line break of the name is left out). */
export function mentionText(name: string, user: string): string {
  const clean =
    name
      .replace(/[\]\n\r]/g, '')
      .trim()
      .slice(0, 100) || '?';
  return `@[${clean}](user:${user})`;
}

/** Where a clip of `text` at `limit` ends without cutting a mention in half: a mention the limit falls into is kept
 *  whole (the clip ends after it), so a clipped prompt never shows a mention's raw form or a part of its ID. */
export function mentionClip(text: string, limit: number): number {
  for (const match of text.matchAll(MENTION_RE)) {
    const end = match.index + match[0].length;
    if (match.index < limit && limit < end) return end;
  }
  return limit;
}

/** The people `text` mentions, in their first order, each once - all of them, never cut: a prompt that names more
 *  than `MENTION_MAX`, the most the hub's route takes, is refused by the composer with a sentence before it is sent. */
export function mentionedIn(text: string): string[] {
  const found: string[] = [];
  for (const match of text.matchAll(MENTION_RE)) if (!found.includes(match[2]!)) found.push(match[2]!);
  return found;
}

/** A text in parts: plain text and mentions, for the reader's rendering. */
export type TextPart =
  | { readonly kind: 'text'; readonly text: string }
  | { readonly kind: 'mention'; readonly name: string; readonly user: string };

/** `text` split into plain parts and mentions (module comment). */
export function mentionParts(text: string): TextPart[] {
  const parts: TextPart[] = [];
  let at = 0;
  for (const match of text.matchAll(MENTION_RE)) {
    if (match.index > at) parts.push({ kind: 'text', text: text.slice(at, match.index) });
    parts.push({ kind: 'mention', name: match[1]!, user: match[2]! });
    at = match.index + match[0].length;
  }
  if (at < text.length) parts.push({ kind: 'text', text: text.slice(at) });
  return parts;
}

/** What the hub answered a mention: the people it stored and told, and those it skipped (they do not read the task). */
export interface MentionAnswer {
  readonly mentioned: readonly string[];
  readonly skipped: readonly string[];
}

const isIds = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string');

/** Names the people `users` mentioned in the stored text `event` of `task` to the hub (nothing for nobody); at most
 *  `MENTION_MAX`, which the composer holds to (`mentionedIn`): the hub refuses more, nothing is cut here. */
export async function postMentions(
  context: Pick<TasksContext, 'client'>,
  task: string,
  event: string,
  users: readonly string[],
): Promise<MentionAnswer> {
  if (users.length === 0) return { mentioned: [], skipped: [] };
  const answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(task)}/mentions`, {
    body: { event_id: event, user_ids: users },
  });
  if (!isRecord(answer) || !isIds(answer.mentioned) || !isIds(answer.skipped)) throw new HubError('unavailable', 200);
  return { mentioned: answer.mentioned, skipped: answer.skipped };
}
