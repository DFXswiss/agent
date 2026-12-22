// The header search of work management (ADR-906 section 10, "Top bar"; work package WM-18): a field in the header that
// jumps to a task from anywhere. What the person typed is one of
// - a key (`PAY-12`): resolved through the hub (`resolveKey` of `keys.ts`, the topic that holds its prefix now before
//   one that held it before) - for a reader who can open the organization's sealed events; for any other reader a key
//   stays text (invariant 16);
// - a number (`12`, `#12`): the hub's query `number = 12`, two requests at most (`findByNumber`: the organization's
//   count grouped by workgroup names the workgroup, its task list names the task; a number is the organization's, so at
//   most one task holds it, and the hub answers only a task the reader reads: invariant 2);
// - any other text: a title, which the hub cannot search (titles are sealed, D-906-11 case 1), so the search leads to
//   the title search of the task overview (06-web.md section 5.1a) with the text in its fragment (`#q=`), the one place
//   that searches titles - the header search jumps, the overview's search filters its list, and both stay.
// - a query of the query language (`status = todo AND assignee = currentUser()`; ADR-906 section 6, work package WM-11b):
//   a text the parser of WM-11a takes, or one it refuses that holds an operator of the language or one of its keywords
//   written in capitals as a word of its own (`queryMarked`) - any other text the parser refuses is a title. A text the
//   parser takes without such a mark (`urgency is empty`, `order by urgency`) may as well be a title: it stays a title
//   first, and the query is only offered beside it (`marked` false). The header search does not run the query: it leads
//   it to the query field of the task overview, the one place that applies a query, with the text in the fragment
//   (`#query=`, `overviewQueryPath`), which a browser never sends; a refused marked query is said and never led there.
import { QUERY_TEXT_KEY } from '../calm/query';
import { COMPARE, tokens } from '../query/parse';
import { isProblem, parsedQuery, type QueryProblem } from '../query/search';
import type { Tree } from '../query/parse';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { queryPage } from './children';
import { typedKey, typedNumber } from './parents';

/** What a search text is (module comment). */
export type SearchText =
  | { readonly kind: 'empty' }
  | { readonly kind: 'key'; readonly prefix: string; readonly number: number }
  | { readonly kind: 'number'; readonly number: number }
  | { readonly kind: 'title'; readonly text: string }
  | {
      readonly kind: 'query';
      readonly text: string;
      readonly parsed: Tree | QueryProblem;
      /** The text holds an operator or a keyword in capitals (`queryMarked`); else it may as well be a title. */
      readonly marked: boolean;
    };

/** The most characters of a search text (the overview's search field takes the same). */
export const SEARCH_MAX = 200;

/** The keywords of the query language that mark a refused text as a query when written in capitals. */
const MARK_WORDS: ReadonlySet<string> = new Set(['AND', 'OR', 'NOT', 'IN', 'IS', 'EMPTY', 'ORDER', 'BY']);

/**
 * Whether a text the parser refused was meant as a query (module comment): it holds an operator of the language
 * (`=`, `!=`, `<`, `<=`, `>`, `>=`, `~`, `!~`) or a keyword written in capitals as a word of its own. A text whose
 * characters the tokenizer refuses (an open quote, a character of no query) is read word by word.
 */
export function queryMarked(text: string): boolean {
  const operators: readonly string[] = COMPARE;
  let found: readonly (readonly [string, string, number])[];
  try {
    found = tokens(text);
  } catch {
    // the words between the separators of the language, an operator among them as written
    found = text.split(/[ \t\r\n]+/).map((word) => [operators.includes(word) ? 'symbol' : 'word', word, 0] as const);
  }
  return found.some(
    ([kind, value]) => (kind === 'symbol' && operators.includes(value)) || (kind === 'word' && MARK_WORDS.has(value)),
  );
}

/** What `text` is (module comment); `keys` false for a reader to whom a key is text (invariant 16). */
export function classifySearch(text: string, keys: boolean): SearchText {
  const trimmed = text.trim().slice(0, SEARCH_MAX);
  if (trimmed === '') return { kind: 'empty' };
  const key = keys ? typedKey(trimmed) : null;
  if (key !== null) return { kind: 'key', ...key };
  const number = typedNumber(trimmed);
  if (number !== null) return { kind: 'number', number };
  const parsed = parsedQuery(trimmed);
  const marked = queryMarked(trimmed);
  if (!isProblem(parsed) || marked) return { kind: 'query', text: trimmed, parsed, marked };
  return { kind: 'title', text: trimmed };
}

/** The title search of the task overview of `org` with `text` (module comment). */
export function overviewSearchPath(org: string, text: string): string {
  return `/o/${encodeURIComponent(org)}/tasks#${new URLSearchParams({ q: text.trim().slice(0, SEARCH_MAX) })}`;
}

/** The query field of the task overview of `org` with the query `text`, in the fragment (module comment). */
export function overviewQueryPath(org: string, text: string): string {
  return `/o/${encodeURIComponent(org)}/tasks#${new URLSearchParams({ [QUERY_TEXT_KEY]: text.trim().slice(0, SEARCH_MAX) })}`;
}

/** The form of the search status for `count` options (`worknav.search.options.*`): `none` for no option - no count and
 *  no word about the arrow keys -, else the plural form of the language (`Intl.PluralRules`: "1 result", "2 results"). */
export function optionsForm(count: number, locale: string): 'none' | 'one' | 'other' {
  if (count === 0) return 'none';
  return new Intl.PluralRules(locale).select(count) === 'one' ? 'one' : 'other';
}

/** The hub part of a query that selects the task with the number `number`. */
export const numberQuery = (number: number): string =>
  JSON.stringify({ where: { field: 'number', op: '=', value: number } });

/** The task of `org` with `number` that the store holds already, or null. */
export function heldByNumber(state: StoreState, org: string, number: number): TaskRow | null {
  return Object.values(state.tasks.tasks).find((row) => row.org_id === org && row.number === number) ?? null;
}

/** The workgroup the hub's count of a query names first: `groups` of `GET /v1/orgs/{org}/tasks/counts` grouped by the
 *  hub field `workgroup`, null when it names none; throws for an answer out of form. */
export function countedWorkgroup(body: unknown): string | null {
  const groups = isRecord(body) ? body.groups : undefined;
  if (!isRecord(groups) || groups.field !== 'workgroup' || !Array.isArray(groups.values)) {
    throw new HubError('unavailable', 200);
  }
  const found = groups.values.find(
    (item: unknown) =>
      isRecord(item) && typeof item.value === 'string' && typeof item.count === 'number' && item.count > 0,
  ) as { readonly value: string } | undefined;
  return found?.value ?? null;
}

/**
 * The task of `org` with `number` that the reader reads (module comment), or null when there is none. Two requests at
 * most, whatever the number of the reader's workgroups: the hub's count of the query `number = n` over the readable
 * workgroups of the organization, grouped by workgroup (`GET /v1/orgs/{org}/tasks/counts?query=…&group=workgroup`,
 * WM-10), names the one workgroup that holds it (a number is held by one task, and the hub counts only what the reader
 * reads: invariant 2); then one page of that workgroup's task list with the same query names the task.
 */
export async function findByNumber(context: TasksContext, org: string, number: number): Promise<string | null> {
  const query = numberQuery(number);
  const params = new URLSearchParams({ query, group: 'workgroup' });
  const counted = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/tasks/counts?${params}`);
  const wg = countedWorkgroup(counted);
  if (wg === null) return null;
  const page = await queryPage(context, wg, { query, before: null, limit: 1 });
  return page.ids[0] ?? null;
}
