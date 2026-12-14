// The own issue types of an organization (ADR-906 section 2; 03-api.md section 4.6.9; work package WM-06): the shared
// type icon of a task of the type `custom` draws the icon code of its own type and its colour, which the hub holds in
// `GET /v1/orgs/{org}/issue-types` (org:member, a route of work management). The answer is whole - at most 100 stored
// own types - so one read per organization and sign-in serves every part; `archived=true`, because an archived type
// stays on its tasks. Read only while the hub has work management on and only by a member of the organization.
import { isRecord } from '../registry';
import { type OwnType, putTypes, typesFailed, typesLoading } from '../store/slices/work';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { isColorName, isIconCode, isLevel } from './codes';

/** The stored bound of own types per organization (ADR-906 section 2, Bounds). */
export const TYPES_MAX = 100;

const reads = new WeakMap<object, Map<string, Promise<void>>>();

/** The own types of an answer, by type ID; null when the answer is out of form. */
export function ownTypes(body: unknown): Record<string, OwnType> | null {
  if (!isRecord(body) || !Array.isArray(body.types) || body.types.length > TYPES_MAX) return null;
  const types: Record<string, OwnType> = {};
  for (const item of body.types) {
    if (!isRecord(item) || typeof item.type_id !== 'string') return null;
    if (!isLevel(item.level) || !isIconCode(item.icon)) return null;
    if (item.color !== null && !isColorName(item.color)) return null;
    types[item.type_id] = { level: item.level, icon: item.icon, color: item.color };
  }
  return types;
}

/** Reads the own types of `org` once per sign-in (a failed read is tried again at the next call). */
export function loadTypes(context: TasksContext, org: string): Promise<void> {
  const { store } = context;
  const byOrg = reads.get(store) ?? new Map<string, Promise<void>>();
  reads.set(store, byOrg);
  const key = `${store.generation} ${org}`;
  const known = byOrg.get(key);
  if (known !== undefined) return known;
  const generation = store.generation;
  typesLoading(store, org);
  const read = (async () => {
    try {
      const body = await context.client.request(
        'GET',
        `/v1/orgs/${encodeURIComponent(org)}/issue-types?archived=true`,
      );
      const types = ownTypes(body);
      if (store.generation !== generation) return;
      if (types === null) throw new Error('out of form');
      putTypes(store, org, types);
    } catch {
      byOrg.delete(key);
      if (store.generation === generation) typesFailed(store, org);
    }
  })();
  byOrg.set(key, read);
  return read;
}

/** The own type `type` of `org`, null while it is not read (or not one of the organization's). */
export const selectOwnType =
  (org: string, type: string) =>
  (state: StoreState): OwnType | null =>
    state.work.types[org]?.types[type] ?? null;
