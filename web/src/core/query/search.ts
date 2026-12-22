// A query of the task overview in the web client (ADR-906 section 6; work package WM-11): the twin of the agent tool's
// `task search` (`agent_platform.tasksearch`) for the page.
//
// 1. The text is parsed (`parse.ts`), every name resolved to its ID through the sealed profiles the browser opened
//    (`queryNames`) and the query split (`plan.ts`). A key (`SEC-12`) is resolved to its task by the hub first
//    (`keyTasks`, `core/work/keys.ts`).
// 2. The hub part - a tree of IDs, codes, numbers and days, never the text or a name - goes to the hub as the filter
//    `query` of the existing task list (`hubQuery`, at most `TREE_MAX` characters), with `tz`, the reader's time zone
//    (`core/work/zone.ts`), for the functions of the reader's day.
// 3. The client part is evaluated over the rows the page loaded (`itemOf`: each row with what the browser opened of
//    its sealed values), in the bounded scan of the page (`ui/screens/tasks/scan.ts`), with the same zone. What the
//    browser cannot open is locked, never empty: a `task.meta` it holds no key for locks the fields of the ticket until
//    a newer readable one carries them, a newest `task.fields` it cannot open locks the labels and the custom field
//    values (`plan.ts`, `sealedValue`).
//
// The overview merges the lists of several workgroups in one order (`core/tasks/overview.ts`), so an `ORDER BY` of a
// query orders the loaded rows in the browser, by the hub's rule (`sortRows`); the hub part is sent without it.
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { isRecord } from '../registry';
import { TITLE_KIND } from '../tasks/directory';
import { selectDefsByTopic, selectFieldsLocked, selectTaskFields } from '../tasks/fields';
import { browserZone, servedZone } from '../work/zone';
import { UTC_ZONE, zoneOf, type Zone } from './days';
import { parse, type QueryError, type Tree } from './parse';
import {
  type CustomField,
  type HubTree,
  type Item,
  Names,
  type Plan,
  PlanError,
  resolve,
  type Reader,
  type ResolvedNode,
  type ResolvedOrder,
  split,
} from './plan';

/** The most characters of the hub's parameter `query` (`agent_hub.tasks.query.MAX_TEXT`). */
export const TREE_MAX = 8192;

/** Why a text is no query here: the parser's code with its position, or the resolver's code with its field. */
export type QueryProblem =
  | { readonly code: string; readonly position: number; readonly field?: undefined }
  | { readonly code: string; readonly field: string; readonly position?: undefined };

/** A query ready to run: what goes to the hub, and what the browser evaluates over the loaded rows. */
export interface Planned {
  /** The hub's parameter `query` (null: no hub part). */
  readonly hub: string | null;
  /** The condition the browser evaluates (null: none). */
  readonly client: ResolvedNode | null;
  /** The order the browser applies to the loaded rows (empty: the list's own). */
  readonly order: readonly ResolvedOrder[];
}

/** The tables of names a query reads, of one organization: per table ID -> name, and the custom fields per topic. */
export interface NameTables {
  readonly workgroups: ReadonlyMap<string, string>;
  readonly topics: ReadonlyMap<string, string>;
  readonly people: ReadonlyMap<string, string>;
  readonly labels: ReadonlyMap<string, string>;
  readonly statuses: ReadonlyMap<string, string>;
  readonly resolutions: ReadonlyMap<string, string>;
  readonly types: ReadonlyMap<string, string>;
  /** Task ID -> the key a query wrote for it (`keyTasks`). */
  readonly tasks: ReadonlyMap<string, string>;
}

/** The names of one organization as the resolver reads them, with the custom fields of every topic of it. */
export function queryNames(state: StoreState, org: string, tables: NameTables): Names {
  const record = (map: ReadonlyMap<string, string>) => Object.fromEntries(map);
  const fields: Record<string, CustomField[]> = {};
  for (const [topic, defs] of selectDefsByTopic(org)(state)) {
    fields[topic] = defs.map((def) => ({
      id: def.id,
      name: def.name,
      type: def.type,
      ...(def.options !== undefined && {
        options: def.options.map((option) => ({ id: option.id, label: option.label })),
      }),
    }));
  }
  return new Names(
    {
      workgroups: record(tables.workgroups),
      topics: record(tables.topics),
      people: record(tables.people),
      labels: record(tables.labels),
      statuses: record(tables.statuses),
      resolutions: record(tables.resolutions),
      types: record(tables.types),
      tasks: record(tables.tasks),
    },
    fields,
  );
}

/** Every key a parsed tree writes (`{key: 'SEC-12'}`), each once, in their order. */
export function writtenKeys(node: unknown): string[] {
  const found: string[] = [];
  const walk = (value: unknown): void => {
    if (Array.isArray(value)) value.forEach(walk);
    else if (typeof value === 'object' && value !== null) {
      const entries = Object.entries(value);
      if (entries.length === 1 && entries[0]![0] === 'key' && typeof entries[0]![1] === 'string') {
        found.push(entries[0]![1]);
      }
      entries.forEach(([, child]) => walk(child));
    }
  };
  walk(node);
  return [...new Set(found)];
}

/** The tree of a text, or the parser's problem. */
export function parsedQuery(text: string): Tree | QueryProblem {
  try {
    return parse(text);
  } catch (error) {
    // the parser refuses with nothing but its own refusal (`QueryError`)
    const refused = error as QueryError;
    return { code: refused.code, position: refused.position };
  }
}

/** Whether a value is a problem rather than a tree. */
export const isProblem = (value: Tree | QueryProblem | Planned): value is QueryProblem => 'code' in value;

/** The hub's parameter of a hub tree without its order, null for an empty one; `query_too_large` beyond the bound. */
export function hubQuery(tree: HubTree): string | null {
  if (tree.where === undefined || tree.where === null) return null;
  const text = JSON.stringify({ where: tree.where });
  if (text.length > TREE_MAX) throw new PlanError('value', 'query_too_large');
  return text;
}

/** A parsed tree resolved and split for the page (module comment), or the problem that stops it. */
export function planned(tree: Tree, names: Names): Planned | QueryProblem {
  let plan: Plan;
  try {
    plan = split(resolve(tree, names));
  } catch (error) {
    // the resolver and the splitter refuse with nothing but their own refusal (`PlanError`)
    const refused = error as PlanError;
    return { code: refused.code, field: refused.field };
  }
  const order = plan.hub.order ?? plan.clientOrder;
  let hub: string | null;
  try {
    hub = hubQuery(plan.hub);
  } catch {
    return { code: 'query_too_large', position: 0 };
  }
  return { hub, client: plan.client, order };
}

/**
 * The reader of the client part: the user, the time of the search and the zone the hub answered for - the zone the
 * page sends, or UTC once the hub refused it and the page read again without it (`servedZone`). The zone is asked
 * whenever the part is evaluated, so rows read again for the UTC day are evaluated for that day: one query, one day.
 */
export function queryReader(user: string, now: number, reported?: () => unknown): Reader {
  const name = reported === undefined ? browserZone() : browserZone(reported);
  return {
    user,
    now,
    get zone(): Zone {
      return zoneOf(servedZone(name)) ?? UTC_ZONE;
    },
  };
}

/** The fields of a ticket (`task.meta`) and the keys the evaluator reads them by. */
const TICKET: Readonly<Record<string, string>> = {
  title: 'title',
  description: 'description',
  github_repo: 'repository',
  github_org: 'github_org',
};
const LOCKED_FIELD = Symbol('locked');

/**
 * Per field of the task's ticket its text or `LOCKED_FIELD`, from its `task.meta` events the store holds, oldest
 * first (`agent_platform.tasksearch.ticket_fields`): a ticket is built field by field, each from the newest event that
 * carries a text for it; an event this browser holds no key for (`locked`) could carry any field, so from it on every
 * field is locked until a newer readable event carries a text for it; an event that does not verify is no event of the
 * task, and a field no event carries is absent (no value).
 */
function ticketOf(state: StoreState, row: TaskRow): ReadonlyMap<string, string | typeof LOCKED_FIELD> {
  const held = new Map<string, string | typeof LOCKED_FIELD>();
  const scope = state.events[row.wg_id];
  if (scope === undefined) return held;
  const entries = [...scope.entries.values()]
    .filter(
      (entry) =>
        (entry.status === 'verified' || entry.status === 'locked') &&
        entry.header!.kind === TITLE_KIND &&
        entry.header!.task === row.task_id,
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    for (const [field, key] of Object.entries(TICKET)) {
      const value = isRecord(entry.body) ? entry.body[field] : undefined;
      if (entry.status === 'locked') held.set(key, LOCKED_FIELD);
      else if (typeof value === 'string') held.set(key, value);
    }
  }
  return held;
}

/**
 * A row as the evaluator reads it: the hub's row and what the browser opened of its sealed values, with what it could
 * not open named as locked, never left empty (ADR-906 section 6): `meta_locked` lists the fields of the ticket that are
 * locked (`ticketOf`), `locked` says it of the labels and the custom field values together (the newest `task.fields`
 * this browser cannot open, `selectFieldsLocked`).
 */
export function itemOf(state: StoreState, row: TaskRow): Item {
  const ticket = ticketOf(state, row);
  const set = selectTaskFields(row.wg_id, row.task_id)(state);
  const text = (key: string) => {
    const value = ticket.get(key);
    return typeof value === 'string' && value !== '' ? value : null;
  };
  return {
    row: row as unknown as Readonly<Record<string, unknown>>,
    sealed: {
      title: text('title'),
      description: text('description'),
      repository: text('repository'),
      github_org: text('github_org'),
      labels: set?.labels ?? [],
      values: set?.values ?? {},
      locked: selectFieldsLocked(row.wg_id, row.task_id)(state),
      meta_locked: Object.values(TICKET).filter((key) => ticket.get(key) === LOCKED_FIELD),
    },
  };
}
