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
//    browser cannot open is locked, never empty: a title that does not verify locks the four fields of the ticket, a
//    `task.fields` the browser cannot open locks the labels and the custom field values (`plan.ts`, `sealedValue`).
//
// The overview merges the lists of several workgroups in one order (`core/tasks/overview.ts`), so an `ORDER BY` of a
// query orders the loaded rows in the browser, by the hub's rule (`sortRows`); the hub part is sent without it.
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { selectTitle } from '../tasks/directory';
import { selectDefsByTopic, selectFieldsLocked, selectTaskFields } from '../tasks/fields';
import { selectMeta } from '../tasks/tickets';
import { browserZone } from '../work/zone';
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

/** The reader of the client part: the user, the time of the search and the zone the page sends to the hub. */
export function queryReader(user: string, now: number, reported?: () => unknown): Reader {
  const name = reported === undefined ? browserZone() : browserZone(reported);
  return { user, now, zone: (zoneOf(name) ?? UTC_ZONE) as Zone };
}

const TICKET = ['title', 'description', 'repository', 'github_org'] as const;

/**
 * A row as the evaluator reads it: the hub's row and what the browser opened of its sealed values. A title the browser
 * cannot verify locks the fields of the ticket (whatever its event held is unknown); a ticket not read yet holds no
 * value; a `task.fields` that cannot be opened locks the labels and the custom field values together.
 */
export function itemOf(state: StoreState, row: TaskRow): Item {
  const title = selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
  const meta = selectMeta(row.wg_id, row.task_id)(state);
  const locked = selectFieldsLocked(row.wg_id, row.task_id)(state);
  const set = selectTaskFields(row.wg_id, row.task_id)(state);
  const metaLocked = title.status === 'unverifiable' ? [...TICKET] : [];
  return {
    row: row as unknown as Readonly<Record<string, unknown>>,
    sealed: {
      title: title.status === 'verified' ? title.text : null,
      description: meta?.description ?? null,
      repository: meta?.github_repo ?? null,
      github_org: meta?.github_org ?? null,
      labels: set?.labels ?? [],
      values: set?.values ?? {},
      locked,
      meta_locked: metaLocked,
    },
  };
}
