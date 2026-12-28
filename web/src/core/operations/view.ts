// What the operation card and the Operations tab show (06-web.md sections 5.2 and 5.4, 03-api.md sections 9 and 10,
// ADR-014): the hub's row (type, live state, error code, `duplicate_of`) joined with the decrypted `operation.params`
// and `operation.result` events of the operation – events of the workgroup scope whose `ref` is the operation.
//
// Events count only when the reader verified them and their body names the same operation (`operation_id`); an event
// that fails is reported with its code, never as content. Without a row (not loaded yet) the state comes from the
// verified result (`status`), else `received`. The subject of `human.question` / `human.approval` is the question
// (KOR-39). Result facts are the links and values of 03-api.md section 9: the PR
// (number, URL), the commit SHA, the pushed branch (SHA, URL), the comment URL, the created branch, the checkout
// commit, the subagent session, the new task title (`task.set_title`: "renamed by session"), the number of listed
// repositories, issues and pull requests, the issue (number, URL) of `github.get_issue`, `github.create_issue` and
// `github.update_issue` with the new state, the pull request of `github.update_pull_request` (HOT-30) with its state,
// and the connected login of `github.request_connection`. The lists of
// `github.list_issues` / `github.list_pull_requests` (`listing`) and the issue of `github.get_issue` with one page of
// comments (`issue`) are read entry by entry: an entry without a number or title is left out. Text from GitHub is
// untrusted and only ever rendered as text; URLs pass `httpsUrl` (`safeUrl` and https only, as the contracts allow).
// A `test.run` (ADR-080) has its kind and the start of its command as subject, run ID and exit code as facts, and
// its checked result (`testRun`: state, summary, log) for the card's "Tests: 3 failed – open log".
// `browser.open` (ADR-085) has the requested URL as subject and the browser ID, the opened URL and the VM's ready time
// as facts; `browser.close` the browser ID, the number of actions and the reason. `subagent.instruct` (ADR-088) has
// the start of its prompt as subject and the subagent session as fact; `subagent.stop` the subagent session as subject
// and fact with its state after the stop. `mac.request` (ADR-325) has its purpose as subject and the dedicated Mac,
// its box and the end of its reservation as facts; `mac.release` the dedicated Mac.
import { safeUrl } from '../chat/links';
import { parseTestRunResult, TEST_RUN_TYPE, type TestRunResult } from '../chat/testrun';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import type { OperationRow } from '../store/slices/operations';
import type { StoreState } from '../store/store';
import { OPERATION_KINDS } from './kinds';
import { operationParts, type ParamsBody, type Part, type ResultBody } from './parts';
import '../i18n/lazy/operations';

export type { ParamsBody, Part, ResultBody } from './parts';

export interface Fact {
  /** Message key suffix (`operations.fact.<label>`). */
  readonly label: string;
  readonly text: string;
  /** External link (https). */
  readonly href?: string;
  /** Internal link to a session (`/o/:org/s/:session`). */
  readonly session?: string;
}

/** One entry of an issue or pull request list. */
export interface ListEntry {
  readonly number: number;
  readonly title: string;
  /** `open` or `closed`; null when the result carries another value. */
  readonly state: string | null;
  readonly draft: boolean;
  readonly author: string | null;
  readonly labels: readonly string[];
  readonly href?: string;
}

/** The list of `github.list_issues` (`issues`) or `github.list_pull_requests` (`pull_requests`). */
export interface Listing {
  readonly kind: 'issues' | 'pull_requests';
  readonly entries: readonly ListEntry[];
  readonly nextPage: number | null;
  readonly truncated: boolean;
}

export interface IssueComment {
  readonly id: string;
  readonly author: string | null;
  readonly body: string;
  readonly createdAt: string | null;
}

/** The issue of `github.get_issue` with one page of its comments. */
export interface IssueContent extends ListEntry {
  readonly stateReason: string | null;
  readonly body: string | null;
  readonly pullRequest: boolean;
  readonly comments: readonly IssueComment[];
  readonly commentsTotal: number | null;
  readonly commentsNextPage: number | null;
  readonly truncated: boolean;
}

export interface OperationView {
  readonly id: string;
  readonly type: string;
  readonly state: string;
  readonly errorCode: string | null;
  /** The device's sentence of a failed operation (verified result), which names the one next step where there is one. */
  readonly errorMessage: string | null;
  readonly duplicateOf: string | null;
  readonly sessionId: string | null;
  readonly createdAt: string | null;
  readonly row: OperationRow | null;
  readonly params: Part<ParamsBody>;
  readonly result: Part<ResultBody>;
  /** A short description from the parameters (repository, PR number, branch, purpose, title). */
  readonly subject: string | null;
  readonly facts: readonly Fact[];
  /** The listed issues or pull requests of a succeeded list operation. */
  readonly listing: Listing | null;
  /** The issue of a succeeded `github.get_issue`. */
  readonly issue: IssueContent | null;
  /** The result of a succeeded `test.run` that follows the contract (state, summary, log). */
  readonly testRun: TestRunResult | null;
}

const text = (value: unknown): string | null => (typeof value === 'string' ? value : null);
const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];

/** Issue and pull request states and state reasons of the contracts (`operations.value.<value>`). */
export const ISSUE_VALUES: ReadonlySet<string> = new Set([
  'open',
  'closed',
  'completed',
  'not_planned',
  'reopened',
  'duplicate',
]);
const known = (value: unknown): string | null => (typeof value === 'string' && ISSUE_VALUES.has(value) ? value : null);

/** The states of a subagent after `subagent.stop` (`operations.value.<value>`, label `stop_state`). */
export const STOP_VALUES: ReadonlySet<string> = new Set(['stopping', 'stopped', 'failed']);
const stopState = (value: unknown): string | null =>
  typeof value === 'string' && STOP_VALUES.has(value) ? value : null;

/** The subagent session a `subagent.*` result names. */
const sessionLink = (result: Readonly<Record<string, unknown>>): Fact[] =>
  typeof result.session_id === 'string'
    ? [{ label: 'session', text: result.session_id, session: result.session_id }]
    : [];

/** The URL if it is an absolute `https:` URL that `safeUrl` keeps, else null. */
export function httpsUrl(value: unknown): string | null {
  const url = typeof value === 'string' ? safeUrl(value) : null;
  return url !== null && new URL(url).protocol === 'https:' ? url : null;
}

/** At most this many characters of a test command are the subject. */
export const SUBJECT_CHARS = 200;

/** The start of a long text: at most `SUBJECT_CHARS` characters. */
function shortened(value: string): string {
  return [...value].length > SUBJECT_CHARS ? `${[...value].slice(0, SUBJECT_CHARS).join('')}…` : value;
}

/** `unit: npm test` of a `test.run`: kind and the start of the command. */
function testSubject(params: Readonly<Record<string, unknown>>): string | null {
  const command = text(params.command);
  if (command === null) return null;
  return `${text(params.kind) ?? 'custom'}: ${shortened(command)}`;
}

/** The start of the `command` a `workvm.request` is for, or null without one. */
function commandOf(params: Readonly<Record<string, unknown>>): string | null {
  const command = text(params.command);
  return command === null ? null : shortened(command);
}

/** A short description of the parameters (module comment). */
export function subjectOf(type: string, params: Readonly<Record<string, unknown>>): string | null {
  if (type === 'subagent.request') return text(params.purpose);
  if (type === 'subagent.instruct') {
    const prompt = text(params.prompt);
    return prompt === null ? null : shortened(prompt);
  }
  if (type === 'subagent.stop') return text(params.session_id);
  if (type === 'task.set_title') return text(params.title);
  // ADR-390 and the VM packages (owner rule of 2026-12-14): a request names its cores (`cpus`) or a command whose
  // script declares them; the `size` of an older request is history
  if (type === 'workvm.request') {
    // what the request named, shown as it is (the hub decided whether it was a size on offer)
    const cores = Number.isSafeInteger(params.cpus) && (params.cpus as number) > 0 ? `${params.cpus} CPU` : null;
    const command = commandOf(params);
    return command !== null && cores !== null ? `${cores}: ${command}` : (command ?? cores ?? text(params.size));
  }
  if (type === 'workvm.release') return text(params.scope) ?? 'task';
  if (type === 'mac.request') return text(params.purpose);
  if (type === 'mac.release') return text(params.scope) ?? 'task';
  if (type === TEST_RUN_TYPE) return testSubject(params);
  if (type === 'browser.open') return text(params.url);
  if (type === 'human.question' || type === 'human.approval') return text(params.question);
  // ADR-351: the title of the task captured for the person
  if (type === 'person.request') return text(params.title);
  const repo = text(params.repo);
  if (repo === null) return null;
  if (typeof params.number === 'number') return `${repo}#${params.number}`;
  if (type === 'github.create_issue' && typeof params.title === 'string') return `${repo}: ${params.title}`;
  const branch = text(params.branch) ?? text(params.head);
  return branch === null ? repo : `${repo} ${branch}`;
}

function link(label: string, value: unknown, href: unknown): Fact[] {
  const url = httpsUrl(href);
  if (typeof value !== 'string' && typeof value !== 'number') return [];
  return [{ label, text: String(value), ...(url !== null && { href: url }) }];
}

const issueLink = (result: Readonly<Record<string, unknown>>): Fact[] =>
  link('issue', typeof result.number === 'number' ? `#${result.number}` : null, result.url);

/** An entry of a list (or the head of an issue); null without a positive integer number or a title. */
function entryOf(value: unknown): ListEntry | null {
  if (!isRecord(value)) return null;
  const { number, title } = value;
  if (typeof number !== 'number' || !Number.isSafeInteger(number) || number < 1 || typeof title !== 'string')
    return null;
  const href = httpsUrl(value.url);
  return {
    number,
    title,
    state: value.state === 'open' || value.state === 'closed' ? value.state : null,
    draft: value.draft === true,
    author: text(value.author),
    labels: strings(value.labels),
    ...(href !== null && { href }),
  };
}

const LIST_KEYS: Readonly<Record<string, Listing['kind']>> = {
  'github.list_issues': 'issues',
  'github.list_pull_requests': 'pull_requests',
};

/** The listed issues or pull requests of a succeeded result (module comment); null for other types. */
export function listingOf(type: string, result: Readonly<Record<string, unknown>>): Listing | null {
  const kind = Object.hasOwn(LIST_KEYS, type) ? LIST_KEYS[type]! : null;
  if (kind === null) return null;
  const items: unknown = result[kind];
  return {
    kind,
    entries: Array.isArray(items) ? items.map(entryOf).filter((entry) => entry !== null) : [],
    nextPage: count(result.next_page),
    truncated: result.truncated === true,
  };
}

function commentOf(value: unknown): IssueComment | null {
  if (!isRecord(value) || typeof value.body !== 'string') return null;
  const id = typeof value.id === 'number' || typeof value.id === 'string' ? String(value.id) : null;
  if (id === null) return null;
  return { id, author: text(value.author), body: value.body, createdAt: text(value.created_at) };
}

/** The issue of a succeeded `github.get_issue` (module comment); null for other types or without number and title. */
export function issueOf(type: string, result: Readonly<Record<string, unknown>>): IssueContent | null {
  if (type !== 'github.get_issue') return null;
  const head = entryOf(result);
  if (head === null) return null;
  const comments = Array.isArray(result.comments) ? result.comments.map(commentOf).filter((c) => c !== null) : [];
  return {
    ...head,
    stateReason: known(result.state_reason),
    body: text(result.body),
    pullRequest: result.pull_request === true,
    comments,
    commentsTotal: count(result.comments_total),
    commentsNextPage: count(result.comments_next_page),
    truncated: result.truncated === true,
  };
}

/** The facts of a succeeded result (module comment). */
export function factsOf(type: string, result: Readonly<Record<string, unknown>>, params: Part<ParamsBody>): Fact[] {
  switch (type) {
    case 'github.create_pull_request':
    case 'github.get_pull_request':
      return link('pull_request', typeof result.number === 'number' ? `#${result.number}` : null, result.url);
    case 'github.commit':
      return link('commit', result.commit_sha, null);
    case 'github.push':
      return [...link('branch', result.branch, result.url), ...link('commit', result.sha, null)];
    case 'github.comment':
      return link('comment', result.url, result.url);
    case 'github.create_branch':
      return [...link('branch', result.branch, null), ...link('commit', result.sha, null)];
    case 'github.checkout':
      return link('commit', result.commit_sha, null);
    case 'github.list_repositories':
      return Array.isArray(result.repositories) ? link('repositories', result.repositories.length, null) : [];
    case 'github.list_issues':
      return Array.isArray(result.issues) ? link('issues', result.issues.length, null) : [];
    case 'github.list_pull_requests':
      return Array.isArray(result.pull_requests) ? link('pull_requests', result.pull_requests.length, null) : [];
    case 'github.get_issue':
    case 'github.create_issue':
      return issueLink(result);
    case 'github.update_issue':
      return [
        ...issueLink(result),
        ...link('state', known(result.state), null),
        ...link('state_reason', known(result.state_reason), null),
      ];
    case 'github.update_pull_request':
      return [
        ...link('pull_request', typeof result.number === 'number' ? `#${result.number}` : null, result.url),
        ...link('state', known(result.state), null),
      ];
    case 'github.request_connection':
      return link('login', result.login, null);
    case 'subagent.request':
    case 'subagent.instruct':
      return sessionLink(result);
    case 'subagent.stop':
      return [...sessionLink(result), ...link('stop_state', stopState(result.state), null)];
    case 'task.set_title':
      return params.status === 'verified' ? link('title', params.value.params.title, null) : [];
    case 'workvm.request':
    case 'workvm.release':
      return link('workvm', result.workvm_id, null);
    case 'mac.request':
      return [
        ...link('mac', result.mac_id, null),
        ...link('box', result.box, null),
        ...link('until', result.until, null),
      ];
    case 'mac.release':
      return link('mac', result.mac_id, null);
    case TEST_RUN_TYPE:
      return [...link('run', result.run_id, null), ...link('exit_code', result.exit_code, null)];
    case 'browser.open':
      return [
        ...link('browser', result.browser_id, null),
        ...link('url', result.url, result.url),
        ...link('ready_ms', result.ready_ms, null),
      ];
    case 'browser.close':
      return [
        ...link('browser', result.browser_id, null),
        ...link('actions', result.actions, null),
        ...link('reason', result.reason, null),
      ];
    default:
      return [];
  }
}

/** The view of `operation` (module comment); `row` from the slice when known. */
export function operationView(
  entries: Iterable<EventEntry>,
  operation: string,
  row: OperationRow | null,
): OperationView {
  const { params, result } = operationParts(entries, operation, row);
  const type = row?.type ?? (params.status === 'verified' ? params.value.type : 'unknown');
  const state = row?.state ?? (result.status === 'verified' ? result.value.status : 'received');
  const succeeded = result.status === 'verified' && result.value.result !== null ? result.value.result : null;
  const failure = result.status === 'verified' ? result.value.error : null;
  const errorCode = row?.error_code ?? failure?.code ?? null;
  return {
    id: operation,
    type,
    state,
    errorCode,
    // the sentence only of the failure the card names (the row's code may be newer than the result)
    errorMessage: failure !== null && failure.code === errorCode ? failure.message : null,
    duplicateOf: row?.duplicate_of ?? null,
    sessionId: row?.session_id ?? null,
    createdAt: row?.created_at ?? null,
    row,
    params,
    result,
    subject: params.status === 'verified' ? subjectOf(type, params.value.params) : null,
    facts: succeeded === null ? [] : factsOf(type, succeeded, params),
    listing: succeeded === null ? null : listingOf(type, succeeded),
    issue: succeeded === null ? null : issueOf(type, succeeded),
    testRun: succeeded === null || type !== TEST_RUN_TYPE ? null : parseTestRunResult(succeeded),
  };
}

/** A memoized selector of the view of `operation` in workgroup `wg`. */
export function selectOperation(wg: string, operation: string): (state: StoreState) => OperationView {
  let last: { scope: unknown; row: unknown; view: OperationView } | null = null;
  return (state) => {
    const scope = state.events[wg];
    const row = state.operations.rows[operation] ?? null;
    if (last !== null && last.scope === scope && last.row === row) return last.view;
    const view = operationView(scope?.entries.values() ?? [], operation, row);
    last = { scope, row, view };
    return view;
  };
}

/**
 * A memoized selector of the task of `operation` in workgroup `wg`: the one the hub's row and the signed headers of its
 * verified events name; null while neither is known, and when two of them disagree (the row never overrules an event).
 */
export function selectOperationTask(wg: string, operation: string): (state: StoreState) => string | null {
  let last: { scope: unknown; named: string | undefined; task: string | null } | null = null;
  return (state) => {
    const named = state.operations.rows[operation]?.task_id;
    const scope = state.events[wg];
    if (last !== null && last.scope === scope && last.named === named) return last.task;
    const tasks = new Set<string>(named === undefined ? [] : [named]);
    for (const { status, header } of scope?.entries.values() ?? []) {
      if (status !== 'verified' || header!.ref !== operation || typeof header!.task !== 'string') continue;
      if (OPERATION_KINDS.some((kind) => kind === header!.kind)) tasks.add(header!.task);
    }
    const task = tasks.size === 1 ? [...tasks][0]! : null;
    last = { scope, named, task };
    return task;
  };
}

/** Where an operation's chat item lives: the org, workgroup and task of its verified event at `seq`, or null. */
export function locateOperation(
  state: StoreState,
  seq: number,
  operation: string,
): { readonly org: string; readonly wg: string; readonly task: string } | null {
  for (const [scopeId, scope] of Object.entries(state.events)) {
    const entry = scope.entries.get(seq);
    if (entry?.status !== 'verified' || entry.header!.ref !== operation) continue;
    return { org: entry.org, wg: scopeId, task: entry.header!.task as string };
  }
  return null;
}

/**
 * The purpose of a subagent child from its origin operation (`subagent.request` parameters): the hub names the
 * operation (`origin_operation_id`), so its verified result must name this child (a hub could swap purposes); null
 * while the parameters are not read or carry no purpose.
 */
export function purposeOf(
  view: OperationView,
  child: string,
):
  | { readonly status: 'verified'; readonly text: string }
  | { readonly status: 'unverifiable'; readonly code: string }
  | null {
  const result = view.result.status === 'verified' ? view.result.value.result : null;
  if (result !== null && result.session_id !== child) return { status: 'unverifiable', code: 'header_invalid' };
  if (view.params.status === 'unverifiable') return { status: 'unverifiable', code: view.params.code };
  const purpose = view.params.status === 'verified' ? view.params.value.params.purpose : undefined;
  return typeof purpose === 'string' ? { status: 'verified', text: purpose } : null;
}
