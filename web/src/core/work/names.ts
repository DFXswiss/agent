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
import { pullEvents, pullOnce, type TasksContext } from '../tasks/pull';

export const TOPIC_KEY_KIND = 'topic.key';
export const TYPE_KIND = 'type.profile';
export const WORKFLOW_KIND = 'workflow.profile';
/** The names and quick filters of a board (`board.profile`, ref = the board's ID), read and written by
 *  `core/work/boards.ts`. */
export const BOARD_KIND = 'board.profile';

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

/** A body of `topic.key` as the sidebar names it: the one check `topicKeyBody` (end of this module), which the agent
 *  tool's `taskkeys.fits` mirrors and the settings of a topic share, so every reader takes the same newest body in
 *  form. */
function topicKey(body: unknown): TopicKey | null {
  const found = topicKeyBody(body);
  return found === null ? null : { key: found.key, former: found.former };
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

/** Whether the signed-in person can open the sealed events of `org` (invariant 16), told apart from not knowing yet:
 *  `unknown` while the person or the verified log is not read, `readable` with the organization scope, `none` without
 *  it (a support person of a released workgroup). The one check of it; `orgSealed` is its yes-or-no form. */
export const orgScope =
  (org: string) =>
  (state: StoreState): 'unknown' | 'readable' | 'none' => {
    const user = state.me.userId;
    const log = orgEntry(state.orgs, org).log;
    if (user === null || log === null) return 'unknown';
    return log.state.canRead(user, ORG, org) ? 'readable' : 'none';
  };

/**
 * Whether the signed-in person can open the sealed events of `org` (invariant 16): a member whose verified log gives
 * them the organization scope. A support person of a released workgroup, a person whose log is not verified yet and a
 * signed-out browser cannot (`orgScope` `readable`).
 */
export const orgSealed =
  (org: string) =>
  (state: StoreState): boolean =>
    orgScope(org)(state) === 'readable';

/**
 * Pulls the key prefixes, the names of the own types and the names of the workflows' statuses of `org` once per
 * sign-in. Called only while the hub has work management on and only for a reader of the organization's scope.
 */
export function loadWorkNames(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND], pages: NAME_PAGES });
}

/** Reads the key prefixes, the names of the own types and the names of the workflows' statuses of `org` again (newest
 *  pages first): at every visit of a page whose content they are - the page of an automation rule (WM-15a; 06-web.md
 *  section 12.2a). Only while the hub has work management on and only for a reader of the organization's scope. */
export function readWorkNames(context: TasksContext, org: string): Promise<number> {
  return pullEvents(context, org, org, { kinds: [TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND], pages: NAME_PAGES });
}

/** Reads the key prefixes of the topics of `org` again (newest pages first): at every visit of a page that shows them -
 *  the list of topics and the shell of a topic (WM-18; 06-web.md section 12.2a). Only while the hub has work management
 *  on and only for a reader of the organization's scope. */
export function readTopicKeys(context: TasksContext, org: string): Promise<number> {
  return pullEvents(context, org, org, { kinds: [TOPIC_KEY_KIND], pages: NAME_PAGES });
}

/** The name of a resolution of the organization (ADR-906 section 1): read only by the status button (WM-08). */
export const RESOLUTION_KIND = 'resolution.profile';

/** The names a move of the status button shows (WM-08): of the workflows' transitions and of the resolutions. */
export interface MoveNames {
  /** Transition ID → its name (the newest profile of each workflow; a transition without one shows its target). */
  readonly transitions: ReadonlyMap<string, string>;
  /** Resolution ID → its name (the built-in resolution has none: its name is the client's). */
  readonly resolutions: ReadonlyMap<string, string>;
}

function transitionNames(body: unknown): [string, string][] {
  if (!isRecord(body) || !isRecord(body.transitions)) return [];
  const entries = Object.entries(body.transitions);
  return entries.length <= 400 && entries.every(([, name]) => isName(name)) ? (entries as [string, string][]) : [];
}

const moveNamesOf = memoize((scope: ScopeEvents): MoveNames => {
  const transitions = new Map<string, [string, string][]>();
  const resolutions = new Map<string, string>();
  const entries = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && typeof entry.header!.ref === 'string')
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const ref = entry.header!.ref as string;
    // only a profile in form names its transitions (`statusNames`), the newest one in form wins
    if (entry.header!.kind === WORKFLOW_KIND && statusNames(entry.body) !== null) {
      transitions.set(ref, transitionNames(entry.body));
    } else if (entry.header!.kind === RESOLUTION_KIND) {
      const name = isRecord(entry.body) ? entry.body.name : undefined;
      if (isName(name)) resolutions.set(ref, name);
    }
  }
  return { transitions: new Map([...transitions.values()].flat()), resolutions };
});

const NO_MOVE_NAMES: MoveNames = { transitions: new Map(), resolutions: new Map() };

/** The names of the transitions and resolutions of `org` the reader has opened (none before they are read). */
export const selectMoveNames =
  (org: string) =>
  (state: StoreState): MoveNames => {
    const scope = state.events[org];
    return scope === undefined ? NO_MOVE_NAMES : moveNamesOf(scope);
  };

/**
 * Pulls the names of the resolutions of `org` once per sign-in, when the status button asks for a resolution: only
 * while the hub has work management on and only for a reader of the organization's scope.
 */
export function loadResolutionNames(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [RESOLUTION_KIND], pages: NAME_PAGES });
}

/** Reads the names of the resolutions of `org` again (newest pages first): at every visit of a page whose content they
 *  are - the page of an automation rule (WM-15a; 06-web.md section 12.2a). Only while the hub has work management on and
 *  only for a reader of the organization's scope. */
export function readResolutionNames(context: TasksContext, org: string): Promise<number> {
  return pullEvents(context, org, org, { kinds: [RESOLUTION_KIND], pages: NAME_PAGES });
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

/** The former prefixes a topic's key keeps at most (`body_topic_key`, `agent_platform.taskkeys.FORMER_MAX`). */
export const FORMER_MAX = 10;

/** The body of a `topic.key` event in its contract, as the agent tool checks it (`agent_platform.taskkeys.fits`): the
 *  two fields `key` and `former_keys`, the former prefixes each once, at most `FORMER_MAX`, none of them the key; else
 *  null - a member wrote it, the hub cannot check a sealed body, so one that does not fit is no prefix. */
export function topicKeyBody(body: unknown): { key: string; former: string[] } | null {
  if (!isRecord(body) || Object.keys(body).length !== 2 || typeof body.key !== 'string') return null;
  if (!PREFIX_RE.test(body.key) || !Array.isArray(body.former_keys) || body.former_keys.length > FORMER_MAX)
    return null;
  const former = body.former_keys;
  if (!former.every((item) => typeof item === 'string' && PREFIX_RE.test(item) && item !== body.key)) return null;
  if (new Set(former).size !== former.length) return null;
  return { key: body.key, former: former as string[] };
}
