// The types the type field of the task page offers (ADR-906 section 2, "A topic chooses which types it offers"; work
// package WM-08). A topic's list is the hub's (`GET /v1/orgs/{org}/topics/{topic}/types`, org:member, WM-03): the
// entries that are not hidden, in their order. A topic without a list - `listed` false -, a task without a topic and a
// list whose every offered entry is an own type archived since offer the five built-in types and the live own types of
// the organization, as the hub takes them. The type a task holds stays offered, also when the list hides it. The hub
// judges the choice again when it is written (`400` at `/issue_type` or `/type_id`), so this only keeps the field from
// offering what the hub would refuse.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { OwnType } from '../store/slices/work';
import type { TasksContext } from '../tasks/pull';
import { type BuiltInType, isIssueType } from './codes';

/** One type to choose: a built-in type, or `custom` with the own type's ID. */
export interface Offered {
  readonly issue_type: string;
  readonly type_id: string | null;
}

/** The most entries a topic's list holds (the hub's bound). */
export const OFFER_MAX = 105;

const BUILT_INS: readonly BuiltInType[] = ['epic', 'story', 'task', 'bug', 'subtask'];

/** The five built-in types and the live own types (a topic without a list; the own types newest first by ID). */
export function defaultOffer(own: Readonly<Record<string, OwnType>>): Offered[] {
  const live = Object.entries(own)
    .filter(([, type]) => type.archived !== true)
    .map(([id]) => id)
    .sort()
    .reverse();
  return [
    ...BUILT_INS.map((type) => ({ issue_type: type, type_id: null })),
    ...live.map((id) => ({ issue_type: 'custom', type_id: id })),
  ];
}

/** The entries a topic's list answer offers; null for a topic without a list; throws for an answer out of form. */
export function parseOffer(body: unknown, own: Readonly<Record<string, OwnType>>): Offered[] | null {
  const topic = isRecord(body) ? body.topic : undefined;
  if (!isRecord(topic) || typeof topic.listed !== 'boolean' || !Array.isArray(topic.types)) {
    throw new HubError('unavailable', 200);
  }
  if (topic.types.length > OFFER_MAX) throw new HubError('unavailable', 200);
  const offered: Offered[] = [];
  for (const item of topic.types) {
    if (!isRecord(item) || !isIssueType(item.issue_type) || typeof item.hidden !== 'boolean') {
      throw new HubError('unavailable', 200);
    }
    const typeId = typeof item.type_id === 'string' ? item.type_id : null;
    if ((item.issue_type === 'custom') !== (typeId !== null)) throw new HubError('unavailable', 200);
    if (!item.hidden) offered.push({ issue_type: item.issue_type, type_id: typeId });
  }
  if (!topic.listed) return null;
  // a list that offers only own types archived since offers like no list (the hub's rule)
  const usable = offered.some((item) => item.type_id === null || own[item.type_id]?.archived !== true);
  return usable ? offered : null;
}

/** The types a task of `topic` may take (module comment); `own` the organization's own types as the store holds them. */
export async function loadOffer(
  context: Pick<TasksContext, 'client'>,
  org: string,
  topic: string | null,
  own: Readonly<Record<string, OwnType>>,
): Promise<Offered[]> {
  if (topic === null) return defaultOffer(own);
  const body = await context.client.request(
    'GET',
    `/v1/orgs/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/types`,
  );
  return parseOffer(body, own) ?? defaultOffer(own);
}

/** `offered` with the type the task holds (it stays, also where the list no longer offers it), each once. */
export function withHeld(offered: readonly Offered[], held: Offered): Offered[] {
  const same = (item: Offered) => item.issue_type === held.issue_type && item.type_id === held.type_id;
  return offered.some(same) ? [...offered] : [held, ...offered];
}
