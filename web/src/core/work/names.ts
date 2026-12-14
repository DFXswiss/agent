// The sealed names of work management that the shared parts show (ADR-906 sections 1, 2 and 12; work package WM-06):
// the key prefix of a topic (`topic.key`), the name of an own issue type (`type.profile`) and the names of the statuses
// of a workflow (`workflow.profile`). Each is an event of the organization's scope, header `ref` = the object's ID,
// and the newest verified event of a `ref` wins (`contracts/events/objects.json`). This module is code of the feature:
// its loaders run only while the hub has work management on (`core/work/features.ts`), and it is the one module beside
// the lists of all kinds that names these kinds in a read (`tests/core/work/kinds.test.ts`).
//
// **Invariant 16.** A reader who cannot open the organization's sealed events - a support person, who reads the
// workgroup scope of a released workgroup only (ADR-096 section 2) - sees no name sealed for the organization. Such a
// reader holds no right on the organization scope (`canRead` of the verified log), and `orgSealed` says so; the parts
// then name a task by its handle `#<number>`, a status by its category and a type by its built-in label
// (`core/work/naming.ts`). Nothing is released or copied for such a reader.
import { ORG } from '../log/state';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { isRecord } from '../registry';
import { pullOnce, type TasksContext } from '../tasks/pull';

export const TOPIC_KEY_KIND = 'topic.key';
export const TYPE_KIND = 'type.profile';
export const WORKFLOW_KIND = 'workflow.profile';

/** Pages of each kind pulled at most, newest first (as the topics, `TOPIC_PAGES` of `core/tasks/tickets.ts`). */
export const NAME_PAGES = 5;

/** A key prefix: an upper-case letter, then up to nine upper-case letters or digits (`body_topic_key`). */
export const PREFIX_RE = /^[A-Z][A-Z0-9]{0,9}$/;

/** The key prefix of a topic and its former prefixes, newest first. */
export interface TopicKey {
  readonly key: string;
  readonly former: readonly string[];
}

/** The sealed names of one organization. */
export interface WorkNames {
  /** Topic ID → its key prefix. */
  readonly keys: ReadonlyMap<string, TopicKey>;
  /** Own type ID → its name. */
  readonly types: ReadonlyMap<string, string>;
  /** Status ID → its name (the newest profile of each workflow; a status ID belongs to one workflow). */
  readonly statuses: ReadonlyMap<string, string>;
}

const isName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && value.length <= 60 && !/[\r\n]/.test(value);

function topicKey(body: unknown): TopicKey | null {
  if (!isRecord(body) || typeof body.key !== 'string' || !PREFIX_RE.test(body.key)) return null;
  const former = Array.isArray(body.former_keys) ? body.former_keys : null;
  if (former === null || former.length > 10) return null;
  if (!former.every((item) => typeof item === 'string' && PREFIX_RE.test(item) && item !== body.key)) return null;
  return { key: body.key, former: former as string[] };
}

function statusNames(body: unknown): [string, string][] | null {
  if (!isRecord(body) || !isName(body.name) || !isRecord(body.statuses)) return null;
  const entries = Object.entries(body.statuses);
  return entries.length <= 100 && entries.every(([, name]) => isName(name)) ? (entries as [string, string][]) : null;
}

const namesOf = memoize((scope: ScopeEvents): WorkNames => {
  const keys = new Map<string, TopicKey>();
  const types = new Map<string, string>();
  const workflows = new Map<string, [string, string][]>();
  const entries = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && typeof entry.header!.ref === 'string')
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const ref = entry.header!.ref as string;
    const kind = entry.header!.kind;
    // a body out of its contract is no profile: the newest one in form wins
    if (kind === TOPIC_KEY_KIND) {
      const found = topicKey(entry.body);
      if (found !== null) keys.set(ref, found);
    } else if (kind === TYPE_KIND) {
      const name = isRecord(entry.body) ? entry.body.name : undefined;
      if (isName(name)) types.set(ref, name);
    } else if (kind === WORKFLOW_KIND) {
      const found = statusNames(entry.body);
      if (found !== null) workflows.set(ref, found);
    }
  }
  return { keys, types, statuses: new Map([...workflows.values()].flat()) };
});

const NO_NAMES: WorkNames = { keys: new Map(), types: new Map(), statuses: new Map() };

/** The sealed names of `org` the reader has opened (none before the organization's events are read). */
export const selectWorkNames =
  (org: string) =>
  (state: StoreState): WorkNames => {
    const scope = state.events[org];
    return scope === undefined ? NO_NAMES : namesOf(scope);
  };

/**
 * Whether the signed-in person can open the sealed events of `org` (invariant 16): a member whose verified log gives
 * them the organization scope. A support person of a released workgroup, a person whose log is not verified yet and a
 * signed-out browser cannot.
 */
export const orgSealed =
  (org: string) =>
  (state: StoreState): boolean => {
    const user = state.me.userId;
    const log = orgEntry(state.orgs, org).log;
    return user !== null && log !== null && log.state.canRead(user, ORG, org);
  };

/**
 * Pulls the key prefixes, the names of the own types and the names of the workflows' statuses of `org` once per
 * sign-in. Called only while the hub has work management on and only for a reader of the organization's scope.
 */
export function loadWorkNames(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND], pages: NAME_PAGES });
}

/**
 * The topics whose key prefix - current or former - is `prefix`: the current holders first, then the former ones
 * (ADR-906 section 2: a key resolves through the topic that holds its prefix now before one that held it before).
 */
export function topicsOfPrefix(names: WorkNames, prefix: string): { current: string[]; former: string[] } {
  const current: string[] = [];
  const former: string[] = [];
  for (const [topic, key] of names.keys) {
    if (key.key === prefix) current.push(topic);
    else if (key.former.includes(prefix)) former.push(topic);
  }
  return { current: current.sort(), former: former.sort() };
}
