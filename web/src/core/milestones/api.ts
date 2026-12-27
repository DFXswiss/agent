// The hub calls of milestones (ADR-1049 section 7, area `agent_hub.milestones`), each read at the moment a page asks
// for it and handed to that page only - nothing is kept across loads (CONTRIBUTING.md, "The frontend shows what the
// database holds"):
//
// - `listMilestones`: `GET /v1/orgs/{org}/milestones?state=&status=&wg=&task=&limit=&cursor=` - the milestones in the
//   hub's order (open: by due time; ended: the newest change first), of the open ones only those of one `status` when
//   it is named, the hub's `counts` of the open ones and the newest `milestone.profile` of each, opened here
//   (`sealed.ts`).
// - `showMilestone`: `GET /v1/orgs/{org}/milestones/{milestone}` - one milestone with its pull requests (each link row
//   opened like the "Pull requests" view opens it, `openLink`), tasks, checklist items with their texts, the number
//   of rows the reader may not see (`hidden`) and what is missing (`missing`).
// - an edit is `PUT …/{milestone}` with the parts that change; a target replaces the whole target (`time: null`: the
//   end of the day).
// - the writes of people: create (with the sealed profile), edit, cancel, link and unlink a pull request or a task, add,
//   tick and remove a checklist item. Each answers the milestone as the hub evaluated it; the page reads again.
// - `findPullLinks`: the link rows of a pasted pull request in the workgroups a milestone may hold (its own, or every
//   readable one of the organization), the way `pr show` finds them (`findLinks`).
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import type { PullRef } from '../pulls/address';
import { findLinks, isLinkRow, openLink } from '../pulls/links';
import { isRecord } from '../registry';
import type { PullLink } from '../store/slices/pulls';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import {
  checked,
  type Counts,
  isCounts,
  isMilestone,
  isMilestoneItem,
  isMilestonePr,
  isMilestoneTask,
  isMissing,
  type Milestone,
  type MilestoneItem,
  type MilestonePr,
  type MilestoneTask,
  type Missing,
  type Target,
} from './model';
import { openItem, openProfile, type Profile, sealItem, sealProfile, textScope } from './sealed';

/** The most milestones one page of the list asks for (the hub's bound). */
export const PAGE_LIMIT = 50;

/** A milestone of a list with its opened title and goal (null: not readable here). */
export interface Listed {
  readonly milestone: Milestone;
  readonly profile: Profile | null;
}

export interface MilestonePage {
  readonly items: readonly Listed[];
  readonly counts: Counts;
  readonly nextCursor: string | null;
}

export interface ListQuery {
  readonly state?: 'open' | 'ended';
  /** Only the open milestones at risk or overdue (only with `state` open; a hub that does not know it lists every
   *  open one). */
  readonly status?: 'at_risk' | 'overdue';
  readonly wg?: string;
  readonly task?: string;
  readonly limit?: number;
  readonly cursor?: string | null;
}

/** A pull request of a milestone with its link row as the browser opened it (null when the hub's state is `missing`). */
export interface PrRow {
  readonly pr: MilestonePr;
  readonly link: PullLink | null;
}

/** A checklist item with its opened text (null: not readable here). */
export interface ItemRow {
  readonly item: MilestoneItem;
  readonly text: string | null;
}

export interface Detail {
  readonly milestone: Milestone;
  readonly profile: Profile | null;
  readonly prs: readonly PrRow[];
  readonly tasks: readonly MilestoneTask[];
  readonly items: readonly ItemRow[];
  /** The rows of workgroups the reader cannot read, by number only (section 5). */
  readonly hidden: { readonly prs: number; readonly tasks: number };
  /** What is missing, as the hub names it in its order (section 3): the pull requests of this reader that are not
   *  merged and the items not done, by the IDs of the milestone's rows. */
  readonly missing: Missing;
}

/** What a new milestone is made of. */
export interface Draft {
  /** The workgroup; null: a milestone of the organization. */
  readonly wgId: string | null;
  readonly responsibleId: string;
  readonly target: Target;
  readonly profile: Profile;
}

/** What an edit changes; absent parts stay. */
export interface Changes {
  readonly target?: Target;
  readonly responsibleId?: string;
  readonly profile?: Profile;
}

const base = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/milestones`;
const one = (org: string, milestone: string): string => `${base(org)}/${encodeURIComponent(milestone)}`;
const sealedMap = (value: unknown): Record<string, unknown> => (isRecord(value) ? value : {});

/** The milestone of a write's answer (`{milestone, …}`). */
const answered = (answer: unknown): Milestone => checked(isRecord(answer) ? answer.milestone : null, isMilestone);

export async function listMilestones(
  context: TasksContext,
  org: string,
  query: ListQuery = {},
): Promise<MilestonePage> {
  const params = new URLSearchParams();
  params.set('state', query.state ?? 'open');
  if (query.status !== undefined) params.set('status', query.status);
  if (query.wg !== undefined) params.set('wg', query.wg);
  if (query.task !== undefined) params.set('task', query.task);
  params.set('limit', String(query.limit ?? PAGE_LIMIT));
  if (query.cursor !== undefined && query.cursor !== null) params.set('cursor', query.cursor);
  const body = await context.client.request('GET', `${base(org)}?${params.toString()}`);
  if (
    !isRecord(body) ||
    !Array.isArray(body.items) ||
    !body.items.every(isMilestone) ||
    !isCounts(body.counts) ||
    !(body.next_cursor === null || typeof body.next_cursor === 'string')
  ) {
    throw new HubError('unavailable', 200);
  }
  const profiles = sealedMap(body.profiles);
  const items = await Promise.all(
    (body.items as Milestone[]).map(async (milestone) => ({
      milestone,
      profile: await openProfile(
        context.store,
        org,
        textScope(org, milestone.wg_id),
        milestone.id,
        profiles[milestone.id],
      ),
    })),
  );
  return { items, counts: body.counts, nextCursor: body.next_cursor as string | null };
}

/** A pull request of the answer with its link row opened. */
async function prRow(context: TasksContext, org: string, pr: MilestonePr): Promise<PrRow> {
  if (pr.link === null) return { pr, link: null };
  const row = checked(pr.link, isLinkRow);
  return { pr, link: await openLink(context.store, org, pr.wg_id, pr.epoch, pr.tag, row) };
}

export async function showMilestone(context: TasksContext, org: string, milestone: string): Promise<Detail> {
  const body = await context.client.request('GET', one(org, milestone));
  if (
    !isRecord(body) ||
    !isMilestone(body.milestone) ||
    body.milestone.id !== milestone ||
    !Array.isArray(body.prs) ||
    !body.prs.every(isMilestonePr) ||
    !Array.isArray(body.tasks) ||
    !body.tasks.every(isMilestoneTask) ||
    !Array.isArray(body.items) ||
    !body.items.every(isMilestoneItem) ||
    !isRecord(body.hidden) ||
    !Number.isSafeInteger(body.hidden.prs) ||
    !Number.isSafeInteger(body.hidden.tasks) ||
    !isMissing(body.missing)
  ) {
    throw new HubError('unavailable', 200);
  }
  const found = body.milestone;
  const scope = textScope(org, found.wg_id);
  const texts = sealedMap(body.item_texts);
  const [profile, prs, items] = await Promise.all([
    openProfile(context.store, org, scope, found.id, sealedMap(body.profiles)[found.id]),
    Promise.all((body.prs as MilestonePr[]).map((pr) => prRow(context, org, pr))),
    Promise.all(
      (body.items as MilestoneItem[]).map(async (item) => ({
        item,
        text: await openItem(context.store, org, scope, item.id, texts[item.id]),
      })),
    ),
  ]);
  return {
    milestone: found,
    profile,
    prs,
    tasks: body.tasks as MilestoneTask[],
    items,
    hidden: { prs: body.hidden.prs as number, tasks: body.hidden.tasks as number },
    missing: body.missing,
  };
}

/** `target` as a request names it: without a time when it has none (`create`), or with `time: null` (`edit`). */
const targetBody = (target: Target, clear: boolean): Record<string, unknown> => ({
  day: target.day,
  ...(target.time !== null || clear ? { time: target.time } : {}),
  zone: target.zone,
});

/** Creates a milestone (its ID chosen here, the `ref` of its sealed profile); returns its ID. */
export async function createMilestone(context: TasksContext, org: string, draft: Draft): Promise<string> {
  const id = uuid7(context.now());
  const event = await sealProfile(context, org, textScope(org, draft.wgId), id, draft.profile);
  const answer = await context.client.request('POST', base(org), {
    body: {
      id,
      ...(draft.wgId !== null && { wg_id: draft.wgId }),
      responsible_id: draft.responsibleId,
      target: targetBody(draft.target, false),
      event,
    },
  });
  answered(answer);
  return id;
}

/** Changes the target, the responsible person or the title and goal (a new sealed profile). */
export async function editMilestone(
  context: TasksContext,
  org: string,
  milestone: Pick<Milestone, 'id' | 'wg_id'>,
  changes: Changes,
): Promise<Milestone> {
  const event =
    changes.profile === undefined
      ? undefined
      : await sealProfile(context, org, textScope(org, milestone.wg_id), milestone.id, changes.profile);
  const answer = await context.client.request('PUT', one(org, milestone.id), {
    body: {
      ...(changes.target !== undefined && { target: targetBody(changes.target, true) }),
      ...(changes.responsibleId !== undefined && { responsible_id: changes.responsibleId }),
      ...(event !== undefined && { event }),
    },
  });
  return answered(answer);
}

export async function cancelMilestone(context: TasksContext, org: string, milestone: string): Promise<Milestone> {
  return answered(await context.client.request('POST', `${one(org, milestone)}/cancel`, { body: {} }));
}

/** Adds the pull request of a link row; the hub answers `200` either way, its `created` false for the same live link
 *  again (ADR-1049 section 7). */
export async function linkPr(
  context: TasksContext,
  org: string,
  milestone: string,
  link: PullLink,
): Promise<Milestone> {
  const body = { wg_id: link.wg, epoch: link.epoch, tag: link.tag };
  return answered(await context.client.request('POST', `${one(org, milestone)}/prs`, { body }));
}

/** Ends the milestone's link of a pull request (`link` is the milestone's row, not the link row). */
export async function unlinkPr(
  context: TasksContext,
  org: string,
  milestone: string,
  link: string,
): Promise<Milestone> {
  const path = `${one(org, milestone)}/prs/${encodeURIComponent(link)}/end`;
  return answered(await context.client.request('POST', path, { body: {} }));
}

export async function linkTask(
  context: TasksContext,
  org: string,
  milestone: string,
  task: string,
): Promise<Milestone> {
  return answered(await context.client.request('POST', `${one(org, milestone)}/tasks`, { body: { task_id: task } }));
}

export async function unlinkTask(
  context: TasksContext,
  org: string,
  milestone: string,
  link: string,
): Promise<Milestone> {
  const path = `${one(org, milestone)}/tasks/${encodeURIComponent(link)}/end`;
  return answered(await context.client.request('POST', path, { body: {} }));
}

/** Adds a checklist item (its ID chosen here, the `ref` of its sealed text). */
export async function addItem(
  context: TasksContext,
  org: string,
  milestone: Pick<Milestone, 'id' | 'wg_id'>,
  value: string,
): Promise<Milestone> {
  const id = uuid7(context.now());
  const event = await sealItem(context, org, textScope(org, milestone.wg_id), id, value);
  const answer = await context.client.request('POST', `${one(org, milestone.id)}/items`, { body: { id, event } });
  return answered(answer);
}

export async function tickItem(
  context: TasksContext,
  org: string,
  milestone: string,
  item: string,
  done: boolean,
): Promise<Milestone> {
  const path = `${one(org, milestone)}/items/${encodeURIComponent(item)}/done`;
  return answered(await context.client.request('PUT', path, { body: { done } }));
}

export async function removeItem(
  context: TasksContext,
  org: string,
  milestone: string,
  item: string,
): Promise<Milestone> {
  const path = `${one(org, milestone)}/items/${encodeURIComponent(item)}/end`;
  return answered(await context.client.request('POST', path, { body: {} }));
}

/** The link rows of `ref` in `workgroups` (module comment), in the order of the workgroups. */
export async function findPullLinks(
  context: TasksContext,
  org: string,
  workgroups: readonly string[],
  ref: PullRef,
): Promise<PullLink[]> {
  const found: PullLink[] = [];
  for (const wg of workgroups) found.push(...(await findLinks(context, org, wg, ref)));
  return found;
}

/**
 * The catalog code of a failed step: a write the hub refused because the milestone is reached or cancelled is
 * `milestone_ended` (`409 conflict` with `detail.reason`), every other failure its code.
 */
export function milestoneErrorCode(error: unknown): string {
  if (
    error instanceof HubError &&
    error.code === 'conflict' &&
    isRecord(error.detail) &&
    error.detail.reason === 'milestone_ended'
  ) {
    return 'milestone_ended';
  }
  return sendErrorCode(error);
}
