// The organization's configuration of work management in the web client (ADR-906 sections 1 and 2; work package
// WM-19a): its own issue types and its resolutions, read and written through the routes WM-02 and WM-03 built. The hub
// holds IDs, codes and positions (`GET /v1/orgs/{org}/issue-types`, `GET /v1/orgs/{org}/resolutions`, each with
// `archived=true`: the answer is whole, at most 100 stored rows); the names are sealed events of the organization
// (`type.profile`, `resolution.profile`, header `ref` = the object's ID, the newest verified event wins), read to the
// start at every visit of a page that shows them (`readKindToStart`: what a list shows is never decided on a bounded
// pull) and written through `changeOrgEvent`, which reads the `ref`'s newest event first and refuses while it is locked.
//
// A write is the hub's row first, then the name, as the agent tool writes them (`agent_platform.issuetypes.type_save`):
// a new object takes an ID the client chose once (a UUIDv7), so a repeated `PUT` after a lost answer is the same object,
// and a name that could not be stored leaves the row without a name, which the page says and offers to name again.
// Only an admin of the organization writes (D-906-2, the hub decides); every member reads. Code of the feature: called
// only while the hub has work management on and only by a reader of the organization's scope.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type ScopeEvents } from '../store/slices/events';
import { putTypes } from '../store/slices/work';
import { changeOrgEvent, newestByRef, readKindToStart, refLocked } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import {
  type BuiltInType,
  type ColorName,
  type IconCode,
  isColorName,
  isIconCode,
  isIssueType,
  isLevel,
  type Level,
} from './codes';
import { RESOLUTION_KIND, TYPE_KIND } from './names';
import { ownTypes } from './types';

/** The stored bound of either list (ADR-906 sections 1 and 2, Bounds): an answer holds at most this many rows. */
export const CONFIG_ROWS_MAX = 100;

/** The live bounds the hub keeps (`agent_hub.workflows.store`, `agent_hub.workitems.store`): a save beyond them is
 *  refused with `413 quota_exceeded`, which the page says. */
export const RESOLUTIONS_LIVE_MAX = 20;
export const TYPES_LIVE_MAX = 50;

/** The highest position the hub takes (`org-resolution-put.request.json`). */
export const POSITION_MAX = 9999;

/** A sealed name: 1-60 characters on one line (`body_type_profile`, `body_resolution_profile`). */
export const NAME_MAX = 60;

/** A resolution as the hub holds it. */
export interface ResolutionRow {
  readonly id: string;
  readonly position: number;
  readonly archived: boolean;
}

/** A built-in issue type: its code, level and icon; its name is the client's. */
export interface BuiltInRow {
  readonly type: BuiltInType;
  readonly level: Level;
  readonly icon: IconCode;
}

/** An own issue type as the hub holds it. */
export interface OwnTypeRow {
  readonly id: string;
  readonly level: Level;
  readonly icon: IconCode;
  readonly color: ColorName | null;
  readonly archived: boolean;
}

/** The answer of the issue types: the built-in ones and the organization's own, newest first. */
export interface IssueTypes {
  readonly builtIn: readonly BuiltInRow[];
  readonly types: readonly OwnTypeRow[];
}

const out = (): never => {
  throw new HubError('unavailable', 200);
};

/** The resolutions of an answer of `GET …/resolutions` in the hub's order (position, then ID); out of form: null. */
export function parseResolutionRows(body: unknown): ResolutionRow[] | null {
  if (!isRecord(body) || !Array.isArray(body.resolutions) || body.resolutions.length > CONFIG_ROWS_MAX) return null;
  const rows: ResolutionRow[] = [];
  for (const item of body.resolutions) {
    if (!isRecord(item) || typeof item.resolution_id !== 'string') return null;
    if (!Number.isSafeInteger(item.position)) return null;
    if (item.archived_at !== null && typeof item.archived_at !== 'string') return null;
    rows.push({ id: item.resolution_id, position: item.position as number, archived: item.archived_at !== null });
  }
  return rows;
}

/** The answer of `GET …/issue-types`; out of form: null. */
export function parseIssueTypes(body: unknown): IssueTypes | null {
  if (!isRecord(body) || !Array.isArray(body.built_in) || !Array.isArray(body.types)) return null;
  if (body.types.length > CONFIG_ROWS_MAX) return null;
  const builtIn: BuiltInRow[] = [];
  for (const item of body.built_in) {
    if (!isRecord(item) || !isIssueType(item.issue_type) || item.issue_type === 'custom') return null;
    if (!isLevel(item.level) || !isIconCode(item.icon)) return null;
    builtIn.push({ type: item.issue_type, level: item.level, icon: item.icon });
  }
  const types: OwnTypeRow[] = [];
  for (const item of body.types) {
    if (!isRecord(item) || typeof item.type_id !== 'string') return null;
    if (!isLevel(item.level) || !isIconCode(item.icon)) return null;
    if (item.color !== null && !isColorName(item.color)) return null;
    if (item.archived_at !== null && typeof item.archived_at !== 'string') return null;
    types.push({
      id: item.type_id,
      level: item.level,
      icon: item.icon,
      color: item.color,
      archived: item.archived_at !== null,
    });
  }
  return { builtIn, types };
}

// every path is a literal of its route, so the parity check of the routes the web client calls reads it
// (`tests/platform/test_agent_parity.py`)
const seg = encodeURIComponent;

/** Reads every resolution of `org`, the archived ones too. */
export async function readResolutions(context: Pick<TasksContext, 'client'>, org: string): Promise<ResolutionRow[]> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/resolutions?archived=true`);
  return parseResolutionRows(body) ?? out();
}

/**
 * Reads the issue types of `org`, the archived own ones too, and puts the own types into the store's slice that every
 * type icon reads (`core/work/types.ts`), so a change made here is drawn everywhere at once.
 */
export async function readIssueTypes(
  context: Pick<TasksContext, 'client' | 'store'>,
  org: string,
): Promise<IssueTypes> {
  const generation = context.store.generation;
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/issue-types?archived=true`);
  const found = parseIssueTypes(body) ?? out();
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) putTypes(context.store, org, ownTypes(body)!);
  return found;
}

/** Reads every name of `kind` (`type.profile`, `resolution.profile`) of `org` to the start (module comment). */
export function readConfigNames(context: TasksContext, org: string, kind: string): Promise<number> {
  return readKindToStart(context, org, kind);
}

/** The name of a configured object as the reader sees it: its sealed name, `locked` when its newest event cannot be
 *  opened here, or `none` when it has no name event (a row whose name could not be stored). */
export type ConfigName =
  { readonly kind: 'named'; readonly name: string } | { readonly kind: 'locked' } | { readonly kind: 'none' };

const isName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && value.length <= NAME_MAX && !/[\r\n]/.test(value);

/** The name of the object `ref` of `kind` in the organization's events (`ConfigName`). */
export function configName(scope: ScopeEvents | undefined, kind: string, ref: string): ConfigName {
  if (scope === undefined) return { kind: 'none' };
  if (refLocked(scope, kind, ref)) return { kind: 'locked' };
  const entry = newestByRef(scope, kind).get(ref);
  const name = isRecord(entry?.body) ? entry.body.name : undefined;
  // a body out of its contract is no name (a member wrote it, the hub cannot check a sealed body)
  return isName(name) ? { kind: 'named', name } : { kind: 'none' };
}

/** The names of `refs` of `kind` in the organization's events (`configName`), by ref. */
export function configNames(
  scope: ScopeEvents | undefined,
  kind: string,
  refs: readonly string[],
): ReadonlyMap<string, ConfigName> {
  return new Map(refs.map((ref) => [ref, configName(scope, kind, ref)]));
}

/** A name as the person typed it, trimmed; null when it breaks the rule of the contract (1-60 characters, one line). */
export function checkedName(text: string): string | null {
  const name = text.trim();
  return isName(name) ? name : null;
}

/** Seals `name` as the newest name of `ref` (`changeOrgEvent`: the `ref`'s newest event read first, refused while it is
 *  locked). */
export async function writeConfigName(
  context: TasksContext,
  org: string,
  kind: string,
  ref: string,
  name: string,
): Promise<void> {
  await changeOrgEvent(context, org, kind, ref, () => ({ name }));
}

/** Stores the row of the resolution `id` at `position` (a new one under the client's ID, or a stored one moved). */
export async function putResolution(
  context: Pick<TasksContext, 'client'>,
  org: string,
  id: string,
  position: number,
): Promise<ResolutionRow> {
  const body = await context.client.request('PUT', `/v1/orgs/${seg(org)}/resolutions/${seg(id)}`, {
    body: { position },
  });
  const row = isRecord(body) ? parseResolutionRows({ resolutions: [body.resolution] })?.[0] : undefined;
  return row?.id === id ? row : out();
}

/** What an own type's row holds: a new one names its level, a stored one keeps it (the hub refuses a change). */
export interface TypeFields {
  readonly level: Level;
  readonly icon: IconCode;
  readonly color: ColorName | null;
}

/** Stores the row of the own type `id` (a new one under the client's ID, or a stored one's icon and colour). */
export async function putIssueType(
  context: Pick<TasksContext, 'client'>,
  org: string,
  id: string,
  fields: TypeFields,
): Promise<OwnTypeRow> {
  const body = await context.client.request('PUT', `/v1/orgs/${seg(org)}/issue-types/${seg(id)}`, {
    body: { level: fields.level, icon: fields.icon, color: fields.color },
  });
  const row = isRecord(body) ? parseIssueTypes({ built_in: [], types: [body.type] })?.types[0] : undefined;
  return row?.id === id ? row : out();
}

/** Archives (`archived` true) or restores a resolution or an own type; the answer is its stored row. */
export async function archiveConfig(
  context: Pick<TasksContext, 'client'>,
  org: string,
  what: 'resolutions' | 'issue-types',
  id: string,
  archived: boolean,
): Promise<void> {
  const paths = {
    resolutions: archived
      ? `/v1/orgs/${seg(org)}/resolutions/${seg(id)}/archive`
      : `/v1/orgs/${seg(org)}/resolutions/${seg(id)}/unarchive`,
    'issue-types': archived
      ? `/v1/orgs/${seg(org)}/issue-types/${seg(id)}/archive`
      : `/v1/orgs/${seg(org)}/issue-types/${seg(id)}/unarchive`,
  };
  const body = await context.client.request('POST', paths[what], { body: {} });
  const row = isRecord(body) ? (what === 'resolutions' ? body.resolution : body.type) : undefined;
  const key = what === 'resolutions' ? 'resolution_id' : 'type_id';
  if (!isRecord(row) || row[key] !== id || (row.archived_at !== null) !== archived) out();
}

/** The position of a new resolution: after every stored one (archived ones too, so a restored one keeps its place), at
 *  most the hub's highest. */
export function nextPosition(rows: readonly ResolutionRow[]): number {
  return Math.min(
    POSITION_MAX,
    rows.reduce((top, row) => Math.max(top, row.position + 1), 0),
  );
}

/**
 * The writes that move the live resolution `id` one step (`by` -1 up, +1 down) among the live ones: the new order gets
 * the positions 0, 1, … and only a resolution whose position changes is written, so a list whose positions already
 * count up costs two writes, and one whose positions are equal (all 0, as a list written without positions) gets
 * distinct ones. Empty when the step leaves the list.
 */
export function moveWrites(
  rows: readonly ResolutionRow[],
  id: string,
  by: -1 | 1,
): { readonly id: string; readonly position: number }[] {
  const live = rows.filter((row) => !row.archived);
  const from = live.findIndex((row) => row.id === id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= live.length) return [];
  const order = [...live];
  [order[from], order[to]] = [order[to]!, order[from]!];
  return order.flatMap((row, position) => (row.position === position ? [] : [{ id: row.id, position }]));
}

/** The kind of the name of each configured object. */
export const CONFIG_KIND = { resolutions: RESOLUTION_KIND, 'issue-types': TYPE_KIND } as const;
