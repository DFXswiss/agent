// Who is responsible for a pull request (PR-LIST-OPEN; twin of `pr responsible`, `src/agent_platform/prwho.py`): the
// owner enters a pull request and gets the responsible task and person at once, from the hub's index in one read –
// never a device, never GitHub.
//
// - `readResponsible`: the pull request's tag under every epoch the browser holds of every workgroup of the
//   organization the user reads (the verified log), all named in one `GET /v1/me/pr-involvement?at=…` (ADR-930). A
//   workgroup the user does not read is never named, so no task of it can be answered. Every link and row of an answer
//   is opened and bound to its place (`openLink`, `openEntry`); one that does not verify is counted and left out.
// - The responsible task: the one whose session created (or adopted) the pull request, else the task of a device's
//   link, else of a person's link; every other task that took part follows. A pull request without such a task says so
//   (`linked` false).
// - The responsible person: the task's assignee (`assignee_id`), else the person who opened the task – the signed
//   author of the first of its oldest `task.meta` events (`opened`) that verifies and is no device, an agent account
//   resolved to its person through the verified log (`acting`), as "only mine" does. The hub's `owner_id` is not used.
//   When none resolves, `personError` names why – never an unknown person: `older_hub` (no `assignee_id`/`opened`),
//   `assignee_unresolved`, `opener_unresolved`, `task_unread` (the answer named no row of the task in its workgroup).
// - The title is the task's newest `task.meta` the hub sent (`title`), opened with the workgroup key.
import { CryptoError } from '../crypto/errors';
import { openEvent } from '../crypto/event';
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { isUuid7 } from '../encoding/ids';
import { checkEvent } from '../log/events';
import { AGENT, DEVICE, epochKey, USER, WG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { prLinkKey, prLinkTag } from '../crypto/context';
import { type PullRef, pullKey } from './address';
import { type Entry, openEntry, type Place } from './involvement';
import { heldEpochs, isLinkRow, openLink } from './links';

/** The tags one request names at most (`PLACES_MAX` of `agent_hub.contexts.who`). */
export const PLACES_MAX = 200;

export type PersonError = 'older_hub' | 'assignee_unresolved' | 'opener_unresolved' | 'task_unread';

export interface ResponsiblePerson {
  /** The person (a user of the organization's log). */
  readonly userId: string;
  readonly rule: 'assignee' | 'opener';
  /** The agent account the assignee or the opener was, resolved to `userId`; null for the person itself. */
  readonly via: string | null;
}

export interface ResponsibleTask {
  readonly taskId: string;
  readonly orgId: string;
  readonly wgId: string;
  readonly number: number | null;
  readonly title: string | null;
  readonly person: ResponsiblePerson | null;
  readonly personError: PersonError | null;
}

export interface Responsible {
  /** A task is linked to the pull request (it created it, or a link names it). */
  readonly linked: boolean;
  readonly task: ResponsibleTask | null;
  /** Every other task that took part, in the order of the answer. */
  readonly others: readonly ResponsibleTask[];
  /** Links and rows that did not verify. */
  readonly unverified: number;
}

type Row = Record<string, unknown>;
type State = NonNullable<ReturnType<typeof orgEntry>['log']>['state'];

/** A principal of the verified log that is a person or an agent account (its person through `acting`). */
export function personOf(state: Pick<State, 'principals'>, principal: unknown): string | null {
  if (!isUuid7(principal)) return null;
  const kind = state.principals.get(principal)?.kind;
  return kind === USER || kind === AGENT ? principal : null;
}

/** The person behind a principal of the log: an agent account's person (`via` the agent), else the principal. */
export function resolved(
  state: Pick<State, 'acting'>,
  principal: string,
  rule: ResponsiblePerson['rule'],
): ResponsiblePerson {
  const userId = state.acting(principal);
  return { userId, rule, via: userId === principal ? null : principal };
}

/** The opener: the first verified `task.meta` of `opened` whose author is no device (module comment). */
async function opener(
  context: TasksContext,
  org: string,
  task: string,
  opened: readonly unknown[],
): Promise<string | null> {
  const log = orgEntry(context.store.getState().orgs, org).log!;
  for (const item of opened) {
    if (!isRecord(item)) continue;
    let header: Record<string, unknown>;
    try {
      header = (await checkEvent(item.event, log)).header;
    } catch {
      continue;
    }
    if (header.kind !== 'task.meta' || header.task !== task) continue;
    if (log.state.principals.get(header.author as string)?.kind === DEVICE) continue;
    return personOf(log.state, header.author);
  }
  return null;
}

/** The person responsible for a task of the answer (module comment). */
export async function responsiblePerson(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  row: Row | undefined,
): Promise<{ person: ResponsiblePerson | null; error: PersonError | null }> {
  if (row === undefined || row.org_id !== org || row.wg_id !== wg) return { person: null, error: 'task_unread' };
  if (!('assignee_id' in row) || !Array.isArray(row.opened)) return { person: null, error: 'older_hub' };
  const state = orgEntry(context.store.getState().orgs, org).log!.state;
  if (row.assignee_id !== null) {
    const assignee = personOf(state, row.assignee_id);
    return assignee === null
      ? { person: null, error: 'assignee_unresolved' }
      : { person: resolved(state, assignee, 'assignee'), error: null };
  }
  const author = await opener(context, org, task, row.opened);
  return author === null
    ? { person: null, error: 'opener_unresolved' }
    : { person: resolved(state, author, 'opener'), error: null };
}

/** The title of the task's newest `task.meta` the hub sent, null when it does not verify or is locked. */
async function titleOf(context: TasksContext, org: string, task: string, item: unknown): Promise<string | null> {
  const found = orgEntry(context.store.getState().orgs, org);
  if (!isRecord(item) || found.log === null) return null;
  try {
    const checked = await checkEvent(item.event, found.log);
    const { header } = checked;
    if (header.kind !== 'task.meta' || header.task !== task) return null;
    const key = found.keys.get(epochKey(header.scope as string, header.scope_id as string, header.epoch as number));
    if (key === undefined) return null;
    const body = JSON.parse(fromUtf8(await openEvent(key, item.event, b64uDecode(checked.authorSig)))) as unknown;
    return isRecord(body) && typeof body.title === 'string' ? body.title : null;
  } catch (error) {
    if (error instanceof CryptoError || error instanceof SyntaxError) return null;
    throw error;
  }
}

/** The pull request's tag under every held epoch of every workgroup of `org` the user reads. */
async function placesOf(context: TasksContext, org: string, ref: PullRef): Promise<Place[]> {
  const { store } = context;
  const entry = orgEntry(store.getState().orgs, org);
  const user = store.getState().me.userId;
  if (entry.log === null || user === null) return [];
  const wgs = entry.log.state
    .readableScopes(user)
    .filter(([scope]) => scope === WG)
    .map(([, id]) => id);
  const found: Place[] = [];
  for (const wg of wgs) {
    for (const epoch of heldEpochs(store, org, wg)) {
      const key = entry.keys.get(epochKey(WG, wg, epoch))!;
      found.push({ wg, epoch, key, tag: await prLinkTag(await prLinkKey(key), ref.repo, ref.number) });
    }
  }
  return found.slice(0, PLACES_MAX);
}

interface Lead {
  readonly task: string;
  readonly wg: string;
  readonly rank: number;
  readonly at: string;
}

/** Reads who is responsible for `ref` in `org` (module comment). */
export async function readResponsible(context: TasksContext, org: string, ref: PullRef): Promise<Responsible> {
  const places = await placesOf(context, org, ref);
  if (places.length === 0) return { linked: false, task: null, others: [], unverified: 0 };
  const query = new URLSearchParams(places.map((place) => ['at', `${place.wg}.${place.epoch}.${place.tag}`]));
  const body = await context.client.request('GET', `/v1/me/pr-involvement?${query.toString()}`);
  if (!isRecord(body) || !Array.isArray(body.places) || !Array.isArray(body.tasks)) {
    throw new HubError('unavailable', 200);
  }
  const asked = new Map(places.map((place) => [`${place.wg} ${place.epoch} ${place.tag}`, place]));
  const order: { task: string; wg: string }[] = [];
  let unverified = 0;
  let lead: Lead | null = null;
  const consider = (candidate: Lead) => {
    if (lead === null || candidate.rank < lead.rank || (candidate.rank === lead.rank && candidate.at < lead.at)) {
      lead = candidate;
    }
  };
  for (const item of body.places.filter(isRecord)) {
    const place = asked.get(`${String(item.wg_id)} ${String(item.epoch)} ${String(item.tag)}`);
    const answer = item.answer;
    if (place === undefined || !isRecord(answer)) continue;
    const link: unknown = answer.link;
    if (isRecord(link)) {
      const opened = isLinkRow(link)
        ? await openLink(context.store, org, place.wg, place.epoch, place.tag, link)
        : null;
      if (opened === null || opened.pull === null || pullKey(opened.pull) !== pullKey(ref)) unverified += 1;
      else {
        order.push({ task: opened.taskId, wg: place.wg });
        consider({ task: opened.taskId, wg: place.wg, rank: opened.sessionId !== null ? 1 : 2, at: opened.createdAt });
      }
    }
    for (const row of (Array.isArray(answer.involved) ? answer.involved : []).filter(isRecord)) {
      const entry: Entry | null = await openEntry(place, row);
      if (entry === null) {
        unverified += 1;
        continue;
      }
      order.push({ task: entry.taskId, wg: place.wg });
      if ((entry.role === 'created' || entry.role === 'adopted') && entry.sessionId !== null) {
        consider({ task: entry.taskId, wg: place.wg, rank: 0, at: entry.at });
      }
    }
  }
  const rows = new Map(
    body.tasks.filter(isRecord).flatMap((row) => (isUuid7(row.task_id) ? [[row.task_id, row] as const] : [])),
  );
  const describe = async (task: string, wg: string): Promise<ResponsibleTask> => {
    const row = rows.get(task);
    const { person, error } = await responsiblePerson(context, org, wg, task, row);
    const number = row !== undefined && Number.isSafeInteger(row.number) ? (row.number as number) : null;
    const title = row !== undefined && row.wg_id === wg ? await titleOf(context, org, task, row.title) : null;
    return { taskId: task, orgId: org, wgId: wg, number, title, person, personError: error };
  };
  const chosen = lead as Lead | null;
  const seen = new Set<string>(chosen === null ? [] : [chosen.task]);
  const others: ResponsibleTask[] = [];
  for (const { task, wg } of order) {
    if (seen.has(task)) continue;
    seen.add(task);
    others.push(await describe(task, wg));
  }
  return {
    linked: chosen !== null,
    task: chosen === null ? null : await describe(chosen.task, chosen.wg),
    others,
    unverified,
  };
}
