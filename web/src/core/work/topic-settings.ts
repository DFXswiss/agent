// A topic's settings in the web client (ADR-906 sections 1 and 2; work package WM-19b): the workflow the topic uses,
// its key - the sealed prefix and whether its numbers are started - and the types it offers, read and written through
// the routes WM-02 and WM-03 built. The hub holds IDs, codes, counts and times (`GET /v1/orgs/{org}/topics/{topic}/work`,
// `GET /v1/orgs/{org}/workflows/{workflow}`, `GET`/`PUT /v1/orgs/{org}/topics/{topic}/types`); the names are sealed
// events of the organization - a workflow's name its `workflow.profile`, a topic's prefix its `topic.key` (`{key,
// former_keys}`) -, read to the start at every visit of the page (`readKindToStart`) and a prefix written through
// `changeOrgEvent`, which reads the topic's newest key first and refuses while it is locked (`locked`).
//
// Two writes of a topic's settings are not called here, because the hub answers them over 100 ms (hub-call inventory
// `V-PR2182`): the change of the workflow (`PUT …/workflow` moves up to 2,000 tasks inside the request, `MOVE_MAX`) and
// the start of the numbers (`POST …/keys/start` numbers every task of the topic in one statement); a browser calls them
// after the hub's repair. Only an admin of the organization writes (D-906-2, the hub decides); every member reads. Code
// of the feature: called only while the hub has work management on and only by a reader of the organization's scope.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ScopeEvents } from '../store/slices/events';
import { changeOrgEvent, newestByRef, readKindToStart, refLocked } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { type BuiltInType, isIssueType } from './codes';
import type { OwnTypeRow } from './config';
import { PREFIX_RE, TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND } from './names';

/** The former prefixes a topic's key keeps at most (`body_topic_key`, `agent_platform.taskkeys.FORMER_MAX`). */
export const FORMER_MAX = 10;

/** The most entries a topic's list of types holds (`topic_types.types`, the hub's bound). */
export const TOPIC_TYPES_MAX = 105;

/** The start of a topic's keys: who started them, when, and how many tasks it named with their numbers. */
export interface TopicKeys {
  readonly startedBy: string;
  readonly startedAt: string;
  readonly adopted: number;
}

/** What the hub holds about a topic: the workflow it uses (null: the built-in one) and the start of its keys. */
export interface TopicWork {
  readonly workflow: string | null;
  readonly keys: TopicKeys | null;
}

/** A workflow of the organization without its structure: the hub's numbers of its live statuses and transitions. */
export interface WorkflowFacts {
  readonly id: string;
  readonly liveStatuses: number;
  readonly liveTransitions: number;
  readonly archived: boolean;
}

/** One entry of a topic's list of types: a built-in code, or `custom` with the own type's ID; `hidden` when the topic
 *  keeps it in its list without offering it. */
export interface TopicTypeEntry {
  readonly issueType: string;
  readonly typeId: string | null;
  readonly hidden: boolean;
}

/** The types a topic offers: its own list (`listed`), or none - then it offers the five built-in types and every live
 *  own type, as the hub takes them. */
export interface TopicTypes {
  readonly listed: boolean;
  readonly entries: readonly TopicTypeEntry[];
}

const out = (): never => {
  throw new HubError('unavailable', 200);
};

const isTime = (value: unknown): value is string => typeof value === 'string' && value.length > 0;

/** The answer of `GET …/topics/{topic}/work`; out of form: null. */
export function parseTopicWork(body: unknown, topic: string): TopicWork | null {
  const found = isRecord(body) ? body.topic : undefined;
  if (!isRecord(found) || found.topic_id !== topic) return null;
  if (found.workflow_id !== null && typeof found.workflow_id !== 'string') return null;
  let keys: TopicKeys | null = null;
  if (found.keys !== undefined && found.keys !== null) {
    const held = found.keys;
    if (!isRecord(held) || typeof held.started_by !== 'string' || !isTime(held.started_at)) return null;
    if (!Number.isSafeInteger(held.adopted) || (held.adopted as number) < 0) return null;
    keys = { startedBy: held.started_by, startedAt: held.started_at, adopted: held.adopted as number };
  }
  return { workflow: found.workflow_id, keys };
}

/** The facts of a workflow of an answer of `GET …/workflows/{workflow}`; out of form: null. */
export function parseWorkflowFacts(body: unknown, workflow: string): WorkflowFacts | null {
  const found = isRecord(body) ? body.workflow : undefined;
  if (!isRecord(found) || found.workflow_id !== workflow) return null;
  if (!Number.isSafeInteger(found.live_statuses) || !Number.isSafeInteger(found.live_transitions)) return null;
  if (found.archived_at !== null && !isTime(found.archived_at)) return null;
  return {
    id: workflow,
    liveStatuses: found.live_statuses as number,
    liveTransitions: found.live_transitions as number,
    archived: found.archived_at !== null,
  };
}

/** The answer of `GET` or `PUT …/topics/{topic}/types`; out of form: null. */
export function parseTopicTypes(body: unknown, topic: string): TopicTypes | null {
  const found = isRecord(body) ? body.topic : undefined;
  if (!isRecord(found) || found.topic_id !== topic || typeof found.listed !== 'boolean') return null;
  if (!Array.isArray(found.types) || found.types.length > TOPIC_TYPES_MAX) return null;
  const entries: TopicTypeEntry[] = [];
  for (const item of found.types) {
    if (!isRecord(item) || !isIssueType(item.issue_type) || typeof item.hidden !== 'boolean') return null;
    const typeId = typeof item.type_id === 'string' ? item.type_id : null;
    if ((item.issue_type === 'custom') !== (typeId !== null)) return null;
    entries.push({ issueType: item.issue_type, typeId, hidden: item.hidden });
  }
  return { listed: found.listed, entries };
}

// every path is a literal of its route, so the parity check of the routes the web client calls reads it
// (`tests/platform/test_agent_parity.py`)
const seg = encodeURIComponent;

/** Reads what the hub holds about `topic` of `org` (its workflow and the start of its keys). */
export async function readTopicWork(
  context: Pick<TasksContext, 'client'>,
  org: string,
  topic: string,
): Promise<TopicWork> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/topics/${seg(topic)}/work`);
  return parseTopicWork(body, topic) ?? out();
}

/** Reads the facts of the workflow `workflow` of `org`. */
export async function readWorkflowFacts(
  context: Pick<TasksContext, 'client'>,
  org: string,
  workflow: string,
): Promise<WorkflowFacts> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/workflows/${seg(workflow)}`);
  return parseWorkflowFacts(body, workflow) ?? out();
}

/** Reads the types `topic` of `org` offers. */
export async function readTopicTypes(
  context: Pick<TasksContext, 'client'>,
  org: string,
  topic: string,
): Promise<TopicTypes> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/topics/${seg(topic)}/types`);
  return parseTopicTypes(body, topic) ?? out();
}

/** Stores the list of types of `topic` (every stored entry named, in the new order); the answer is the list as stored. */
export async function putTopicTypes(
  context: Pick<TasksContext, 'client'>,
  org: string,
  topic: string,
  entries: readonly TopicTypeEntry[],
): Promise<TopicTypes> {
  const types = entries.map((entry) => ({ issue_type: entry.issueType, type_id: entry.typeId, hidden: entry.hidden }));
  const body = await context.client.request('PUT', `/v1/orgs/${seg(org)}/topics/${seg(topic)}/types`, {
    body: { types },
  });
  return parseTopicTypes(body, topic) ?? out();
}

/** Reads the names of the workflows and of the own types of `org` to the start (module comment); the keys of the topics
 *  are read by the page's read of its kind (`useConfigPage` with `topic.key`). */
export async function readTopicSettingsNames(context: TasksContext, org: string): Promise<void> {
  await Promise.all([readKindToStart(context, org, WORKFLOW_KIND), readKindToStart(context, org, TYPE_KIND)]);
}

/** A topic's key as the reader sees it: its prefix with the former ones, `locked` when its newest event cannot be
 *  opened here, or `none` when the topic has no prefix yet. */
export type TopicKey =
  | { readonly kind: 'set'; readonly key: string; readonly former: readonly string[] }
  | { readonly kind: 'locked' }
  | { readonly kind: 'none' };

/** The body of a `topic.key` event in its contract (`body_topic_key`); else null - a member wrote it, the hub cannot
 *  check a sealed body. */
export function topicKeyBody(body: unknown): { key: string; former: string[] } | null {
  if (!isRecord(body) || Object.keys(body).length !== 2 || typeof body.key !== 'string') return null;
  if (!PREFIX_RE.test(body.key) || !Array.isArray(body.former_keys) || body.former_keys.length > FORMER_MAX)
    return null;
  const former = body.former_keys;
  if (!former.every((item) => typeof item === 'string' && PREFIX_RE.test(item) && item !== body.key)) return null;
  return { key: body.key, former: former as string[] };
}

/** The key of `topic` in the organization's events (`TopicKey`). */
export function topicKey(scope: ScopeEvents | undefined, topic: string): TopicKey {
  if (scope === undefined) return { kind: 'none' };
  if (refLocked(scope, TOPIC_KEY_KIND, topic)) return { kind: 'locked' };
  const found = topicKeyBody(newestByRef(scope, TOPIC_KEY_KIND).get(topic)?.body);
  return found === null ? { kind: 'none' } : { kind: 'set', key: found.key, former: found.former };
}

/** The topics other than `topic` whose prefix - current or former - is `prefix` (a key resolves through them, so the
 *  prefix is taken, as the agent tool's `topic key` refuses it: `key_taken`). */
export function prefixHolders(scope: ScopeEvents | undefined, topic: string, prefix: string): string[] {
  if (scope === undefined) return [];
  const found: string[] = [];
  for (const [ref, entry] of newestByRef(scope, TOPIC_KEY_KIND)) {
    const body = topicKeyBody(entry.body);
    if (ref !== topic && body !== null && (body.key === prefix || body.former.includes(prefix))) found.push(ref);
  }
  return found.sort();
}

/** A prefix as the person typed it, trimmed and in upper case; null when it breaks the rule of the contract (a letter,
 *  then up to nine letters or digits). */
export function checkedPrefix(text: string): string | null {
  const prefix = text.trim().toUpperCase();
  return PREFIX_RE.test(prefix) ? prefix : null;
}

/** The new key body of a topic whose key is `before` (null: none yet) when it takes `prefix`: the old prefix becomes the
 *  newest former one, a prefix taken back leaves the former ones, at most `FORMER_MAX` kept (as the agent tool writes
 *  it, `agent_platform.issuetypes.topic_key`). */
export function nextKeyBody(
  before: { readonly key: string; readonly former: readonly string[] } | null,
  prefix: string,
): { key: string; former_keys: string[] } {
  let former = before === null ? [] : [...before.former];
  if (before !== null && before.key !== prefix) {
    former = [before.key, ...former.filter((item) => item !== prefix && item !== before.key)];
  }
  return { key: prefix, former_keys: former.filter((item) => item !== prefix).slice(0, FORMER_MAX) };
}

/** Seals `prefix` as the newest key of `topic` (`changeOrgEvent`: the topic's newest key read first, refused while it
 *  is locked); the body follows the key the store holds after that read (`nextKeyBody`). */
export async function writeTopicKey(context: TasksContext, org: string, topic: string, prefix: string): Promise<void> {
  await changeOrgEvent(context, org, TOPIC_KEY_KIND, topic, (state) => {
    const scope = state.events[org];
    const held = scope === undefined ? undefined : newestByRef(scope, TOPIC_KEY_KIND).get(topic);
    return nextKeyBody(topicKeyBody(held?.body), prefix);
  });
}

/** The built-in types in their order (the list a topic without one offers first). */
export const BUILT_IN_TYPES: readonly BuiltInType[] = ['epic', 'story', 'task', 'bug', 'subtask'];

/** The entries a topic without a list offers: the five built-in types, then every live own type newest first (by ID),
 *  as the hub and the task page take them (`core/work/offer.ts`). */
export function defaultEntries(own: readonly OwnTypeRow[]): TopicTypeEntry[] {
  const live = own
    .filter((row) => !row.archived)
    .map((row) => row.id)
    .sort()
    .reverse();
  return [
    ...BUILT_IN_TYPES.map((type) => ({ issueType: type, typeId: null, hidden: false })),
    ...live.map((id) => ({ issueType: 'custom', typeId: id, hidden: false })),
  ];
}

/** The entries a change starts from: the topic's own list, or the default one of a topic without a list. */
export function baseEntries(types: TopicTypes, own: readonly OwnTypeRow[]): readonly TopicTypeEntry[] {
  return types.listed ? types.entries : defaultEntries(own);
}

/** Whether two entries name the same type. */
export const sameType = (a: TopicTypeEntry, b: { readonly issueType: string; readonly typeId: string | null }) =>
  a.issueType === b.issueType && a.typeId === b.typeId;

/** The entries with `entry` offered (`hidden` false) or hidden; null when that would hide the last offered one (the hub
 *  refuses a list that offers nothing). */
export function withHidden(
  entries: readonly TopicTypeEntry[],
  entry: TopicTypeEntry,
  hidden: boolean,
): TopicTypeEntry[] | null {
  const changed = entries.map((item) => (sameType(item, entry) ? { ...item, hidden } : item));
  return changed.some((item) => !item.hidden) ? changed : null;
}

/** The entries with `entry` one step up (`by` -1) or down; null when the step leaves the list. */
export function withMoved(
  entries: readonly TopicTypeEntry[],
  entry: TopicTypeEntry,
  by: -1 | 1,
): TopicTypeEntry[] | null {
  const from = entries.findIndex((item) => sameType(item, entry));
  const to = from + by;
  if (from < 0 || to < 0 || to >= entries.length) return null;
  const order = [...entries];
  [order[from], order[to]] = [order[to]!, order[from]!];
  return order;
}

/** The types `entries` do not name yet that a topic may add: a built-in type, or a live own type (a new entry is only a
 *  live one, the hub's rule), built-in ones first, then own ones newest first. */
export function addable(entries: readonly TopicTypeEntry[], own: readonly OwnTypeRow[]): TopicTypeEntry[] {
  return defaultEntries(own).filter((candidate) => !entries.some((item) => sameType(item, candidate)));
}

/** The entries with `added` at the end, offered; null at the bound. */
export function withAdded(entries: readonly TopicTypeEntry[], added: TopicTypeEntry): TopicTypeEntry[] | null {
  if (entries.length >= TOPIC_TYPES_MAX || entries.some((item) => sameType(item, added))) return null;
  return [...entries, { ...added, hidden: false }];
}
