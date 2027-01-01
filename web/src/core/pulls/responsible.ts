// Who is responsible for a pull request (PR-LIST-OPEN; twin of `pr responsible`, `src/agent_platform/prwho.py`): the
// owner enters a pull request and gets the responsible task and person at once, from the hub's index in one read –
// never a device, never GitHub.
//
// - The hub answers one page of ten tasks and beside it, whatever the page, the rows in which a session made the pull
//   request and the tasks that may answer for it (`made`, contracts/changes/LISTS-TOOK-PART-MADE.md): so the responsible
//   task is found among all that took part, and nothing is read that no list shows. The places of a read are the pull
//   request's tag under every epoch the browser holds of the workgroups of the organization the user reads (the
//   verified log). A workgroup the user does not read is never named, so no task of it can be answered. Every link and
//   row of an answer is opened and bound to its place (`openLink`, `openEntry`); one that does not verify is counted and
//   left out.
// - `readPull` reads the first page over every workgroup (the deep link), `lookupPull` serves "Who worked on a pull
//   request?" of a workgroup's view: one page of the view's workgroup, whose tasks are the list of who worked on it, and
//   one of all others, both with what decides who is responsible. Both read every epoch, in several requests where one
//   does not take them all (`readEveryPart`), so no link and no task that made the pull request is missed.
//   `readOthers` reads the pages of the list of all tasks.
// - The responsible task: the one whose session created (or adopted) the pull request, else the task of a device's
//   link, else of a person's link. A pull request without such a task says so (`linked` false). Of the others that took
//   part the first page follows, in the hub's order, with the hub's total of the list (`others`).
// - The responsible person: the task's assignee (`assignee_id`), else the person who opened the task – the signed
//   author of the first of its oldest `task.meta` events (`opened`) that verifies and is no device, an agent account
//   resolved to its person through the verified log (`acting`). The hub's `owner_id` is not used for a pull request.
//   When none resolves, `personError` names why – never an unknown person: `older_hub` (no `assignee_id`/`opened`),
//   `assignee_unresolved`, `opener_unresolved`, `task_unread` (the answer named no row of the task in its workgroup).
// - The title is the task's newest `task.meta` the hub sent (`title`), opened with the workgroup key.
import { openEvent } from '../crypto/event';
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { isUuid7 } from '../encoding/ids';
import { checkEvent } from '../log/events';
import { AGENT, DEVICE, epochKey, USER, WG } from '../log/state';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { type PullRef, pullKey } from './address';
import {
  type Entry,
  type Involvement,
  involvementOf,
  openEntry,
  type Place,
  placeHolds,
  placeKey,
  placesOf,
  readEveryPart,
  readTookPart,
  taskRows,
  TASKS_PAGE,
  type TookPart,
} from './involvement';
import { isLinkRow, openLink } from './links';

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
  /** The other tasks that took part. */
  readonly others: OtherTasks;
  /** Links and rows that did not verify. */
  readonly unverified: number;
}

/** One page of the list of the tasks that took part, the one that took part last first. */
export interface OtherTasks {
  /** The tasks of the page; beside the responsible task without that one, which stands above them. */
  readonly tasks: readonly ResponsibleTask[];
  /** Every task of the list, the responsible one included, as the hub counts them; null: no number. */
  readonly total: number | null;
  /** The `before` of the next page, null at the end. */
  readonly next: string | null;
  /** Tasks may be missing: there are more epochs than one request takes (`TookPart.cut`). */
  readonly truncated: boolean;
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
  } catch {
    // an event that does not verify or open, or a body that is no JSON: the task is named without a title
    return null;
  }
}

/** The pull request's tag under every held epoch of every workgroup of `org` the user reads, but for `without`. The
 *  newest epochs of every workgroup lead, so a request that cannot take them all leaves none of the workgroups out. */
async function everyPlace(context: TasksContext, org: string, ref: PullRef, without: string | null): Promise<Place[]> {
  const { store } = context;
  const { log } = orgEntry(store.getState().orgs, org);
  const user = store.getState().me.userId;
  if (log === null || user === null) return [];
  const wgs = log.state
    .readableScopes(user)
    .filter(([scope, id]) => scope === WG && id !== without)
    .map(([, id]) => id);
  const held = await Promise.all(wgs.map((wg) => placesOf(context, org, wg, { ref })));
  return held
    .flatMap((places) => places.map((place, nth) => ({ place, nth })))
    .sort((a, b) => a.nth - b.nth)
    .map(({ place }) => place);
}

/** One read of a pull request: every place asked for and the page of the hub. */
export interface PullRead {
  readonly places: readonly Place[];
  readonly page: TookPart;
}

/** The first page over every readable workgroup, with what decides who is responsible (module comment); null from a hub
 *  without the route (`404`). */
export async function readPull(context: TasksContext, org: string, ref: PullRef): Promise<PullRead | null> {
  const places = await everyPlace(context, org, ref, null);
  const page = await readEveryPart(context, places);
  return page === null ? null : { places, page };
}

interface Lead {
  readonly task: string;
  readonly wg: string;
  readonly rank: number;
  readonly at: string;
}

/** What a read says once its links and rows are opened. */
interface Opened {
  readonly candidates: readonly Lead[];
  /** The workgroup of each task something verified names. */
  readonly wgs: ReadonlyMap<string, string>;
  readonly unverified: number;
}

/** Opens the links and rows of a read (module comment). The hub names a link on every page: `all` counts every one that
 *  does not verify, else only that of a task of the page, so the pages of a list count it once. */
async function openRead(
  context: TasksContext,
  org: string,
  ref: PullRef,
  { places, page }: PullRead,
  all: boolean,
): Promise<Opened> {
  const candidates: Lead[] = [];
  const wgs = new Map<string, string>();
  const failed = new Set<unknown>();
  const listed = new Set(page.tasks.map((row) => row.task_id));
  const rowsOf = new Map<string, Row[]>();
  // a row that made the pull request may stand among those of the page as well
  for (const { wg_id, epoch, tag, row } of page.made) {
    const key = placeKey(String(wg_id), Number(epoch), String(tag));
    if (isRecord(row)) rowsOf.set(key, [...(rowsOf.get(key) ?? []), row]);
  }
  for (const place of places) {
    const key = placeKey(place.wg, place.epoch, place.tag);
    const answer = page.answers.get(key);
    const link = answer?.link;
    if (isRecord(link) && (all || listed.has(link.task_id))) {
      const opened = isLinkRow(link)
        ? await openLink(context.store, org, place.wg, place.epoch, place.tag, link)
        : null;
      // the body of a link names the repository as it was called when the link was made
      const named = { repo: place.span?.repo ?? ref.repo, number: ref.number };
      if (opened === null || opened.pull === null || pullKey(opened.pull) !== pullKey(named)) failed.add(link);
      else if (placeHolds(place, opened.createdAt)) {
        wgs.set(opened.taskId, place.wg);
        const rank = opened.sessionId !== null ? 1 : 2;
        candidates.push({ task: opened.taskId, wg: place.wg, rank, at: opened.createdAt });
      }
    }
    const involved = Array.isArray(answer?.involved) ? (answer.involved as unknown[]).filter(isRecord) : [];
    for (const row of [...(rowsOf.get(key) ?? []), ...involved]) {
      const entry: Entry | null = await openEntry(place, row);
      if (entry === null) {
        failed.add(row.id ?? row);
        continue;
      }
      if (!placeHolds(place, entry.at)) continue;
      wgs.set(entry.taskId, place.wg);
      if ((entry.role === 'created' || entry.role === 'adopted') && entry.sessionId !== null) {
        candidates.push({ task: entry.taskId, wg: place.wg, rank: 0, at: entry.at });
      }
    }
  }
  return { candidates, wgs, unverified: failed.size };
}

/** A task with its number, title and person, from its row of the answers. */
async function describe(
  context: TasksContext,
  org: string,
  task: string,
  wg: string,
  row: Row | undefined,
): Promise<ResponsibleTask> {
  const { person, error } = await responsiblePerson(context, org, wg, task, row);
  const number = row !== undefined && Number.isSafeInteger(row.number) ? (row.number as number) : null;
  const title = row !== undefined && row.wg_id === wg ? await titleOf(context, org, task, row.title) : null;
  return { taskId: task, orgId: org, wgId: wg, number, title, person, personError: error };
}

/** The tasks of a page something verified names, in the hub's order, but for `lead`. */
async function tasksOf(
  context: TasksContext,
  org: string,
  page: TookPart,
  wgs: ReadonlyMap<string, string>,
  lead: string | null,
): Promise<OtherTasks> {
  const tasks: ResponsibleTask[] = [];
  for (const row of page.tasks) {
    const task = String(row.task_id);
    const wg = wgs.get(task);
    if (wg !== undefined && task !== lead) tasks.push(await describe(context, org, task, wg, row));
  }
  return { tasks, total: page.total, next: page.next, truncated: page.cut };
}

/** What the lookup of a pull request shows: who is responsible (null from a hub without the route) and who worked on it
 *  in the workgroup of the view. */
export interface PullLookup {
  readonly responsible: Responsible | null;
  readonly involvement: Involvement;
}

/**
 * The lookup of "Who worked on a pull request?" (`ui/pulls/Involved.tsx`, module comment): two reads at once, the
 * workgroup of the view and all others, so each list has its own order and total.
 */
export async function lookupPull(context: TasksContext, org: string, wg: string, ref: PullRef): Promise<PullLookup> {
  const [own, rest] = await Promise.all([placesOf(context, org, wg, { ref }), everyPlace(context, org, ref, wg)]);
  const [mine, theirs] = await Promise.all([readEveryPart(context, own), readEveryPart(context, rest)]);
  const involvement = await involvementOf(context, org, own, mine);
  if (mine === null || theirs === null) return { responsible: null, involvement };
  const others = { places: rest, page: theirs };
  return { responsible: await responsibleOf(context, org, ref, others, { places: own, page: mine }), involvement };
}

/** The responsible task and person of the reads, and the tasks of `listed`, the one whose list follows (module
 *  comment); `own` decides with it. */
export async function responsibleOf(
  context: TasksContext,
  org: string,
  ref: PullRef,
  listed: PullRead,
  own: PullRead | null = null,
): Promise<Responsible> {
  const found = await openRead(context, org, ref, listed, true);
  const beside = own === null ? null : await openRead(context, org, ref, own, true);
  let lead: Lead | null = null;
  for (const candidate of [...found.candidates, ...(beside?.candidates ?? [])]) {
    if (lead === null || candidate.rank < lead.rank || (candidate.rank === lead.rank && candidate.at < lead.at)) {
      lead = candidate;
    }
  }
  const rows = taskRows(
    [...(own === null ? [] : [own]), listed].flatMap(({ page }) => [...page.tasks, ...page.madeTasks]),
  );
  return {
    linked: lead !== null,
    task: lead === null ? null : await describe(context, org, lead.task, lead.wg, rows.get(lead.task)),
    others: await tasksOf(context, org, listed.page, found.wgs, lead?.task ?? null),
    unverified: found.unverified + (beside?.unverified ?? 0),
  };
}

/** One page of the list of every task that took part, with what did not verify on it. */
export interface OthersPage extends OtherTasks {
  readonly unverified: number;
  /** The read was answered `404`: a hub without the route. */
  readonly older: boolean;
}

/** The page behind `before` (null: the first one) of the tasks that took part in every readable workgroup but
 *  `without`: the list the preview of `responsibleOf` leads to, the responsible task in its place; with `oldest` in the
 *  hub's other order. */
export async function readOthers(
  context: TasksContext,
  org: string,
  ref: PullRef,
  without: string | null,
  before: string | null = null,
  oldest = false,
): Promise<OthersPage> {
  const places = await everyPlace(context, org, ref, without);
  const page = await readTookPart(context, places, before, false, TASKS_PAGE, oldest);
  if (page === null) return { tasks: [], total: null, next: null, truncated: false, unverified: 0, older: true };
  const { wgs, unverified } = await openRead(context, org, ref, { places, page }, false);
  return { ...(await tasksOf(context, org, page, wgs, null)), unverified, older: false };
}
