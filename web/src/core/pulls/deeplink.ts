// The GitHub-shaped deep link of one pull request (PR-DEEP-LINK, 06-web.md sections 2.4 and 5.6b): the address
// `/github/<owner>/<repo>/pull/<number>` of this origin names the same pull request as
// `https://github.com/<owner>/<repo>/pull/<number>`, and opens its overview inside the app.
//
// - `deepLinkRef`: the pull request of the route's parameters, by the rules of a pasted address (`parsePullAddress`
//   of `address.ts`: owner and name as GitHub allows them, a number from 1 to `NUMBER_MAX` without leading zero), or
//   null for anything else. Owner and name keep the spelling of the address; the platform compares them in lower case
//   (`pullKey`, and the tag of a link is computed from the lower-case repository), so any spelling finds the same pull
//   request.
// - `findPull`: the pull request over every organization of the user, independent of the organization selected in
//   the app. Per organization one page (`readPull` of `responsible.ts`, `/v1/me/pr-involvement`) names the pull
//   request's tag under every held epoch of every workgroup the user reads by the verified log; a workgroup the user
//   does not read is never named, and the hub answers only the named workgroups the caller reads (`wg:read`, ADR-930),
//   so the page never learns whether an inaccessible workgroup knows the pull request.
//   Every link of an answer is opened with the workgroup key of its epoch and bound to its place (`openLink`); it counts
//   only when its sealed body names exactly this repository and number. The tag binding of `openLink` already refuses
//   a body whose recomputed tag is not the asked one; the comparison of the opened pull request (`pullKey`) is a second
//   guard that holds even if that binding changes. A link that does not open, has no body (`legacy`) or names another
//   pull request is counted as unverified and never shown.
//   The responsible task and person and the first of the other tasks that took part come from the same read
//   (`responsibleOf`); every link stands on it, whatever tasks it holds and however many epochs there are. An
//   organization with further tasks than the read holds is named also when none of those it holds verified.
//   A hub without the one read (`404`) is asked workgroup by workgroup (`findLinks`) and names no responsible part.
//   An organization whose log is not verified yet is verified first (`refreshLog`); one that stays unverified, is
//   blocked or whose read fails is named in `unchecked` with its code, and the others are still shown.
//   A readable workgroup without any key of the browser yet (being unlocked, ADR-058 section 2) cannot be searched and
//   is counted in `locked`.
// - Nothing is kept across loads (CONTRIBUTING "The frontend shows what the database holds"): every call reads anew.
import { WG } from '../log/state';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import { parsePullAddress, type PullRef, pullKey } from './address';
import { placeHolds, placeKey } from './involvement';
import { findLinks, heldEpochs, isLinkRow, openLink } from './links';
import { repoSpans } from './repoNames';
import { readPull, type Responsible, responsibleOf } from './responsible';
import type { PullLink } from './state';

/** The route of the deep link, the path of `https://github.com/<owner>/<repo>/pull/<number>` on this origin. */
export const DEEP_LINK_ROUTE = '/github/:owner/:repo/pull/:number';

/** The route's parameters (absent when the router matched none). */
export interface DeepLinkParams {
  readonly owner?: string | undefined;
  readonly repo?: string | undefined;
  readonly number?: string | undefined;
}

/** The pull request of the route's parameters, null for a malformed address (module comment). */
export function deepLinkRef(params: DeepLinkParams): PullRef | null {
  const { owner, repo, number } = params;
  if (owner === undefined || repo === undefined || number === undefined) return null;
  return parsePullAddress(`${owner}/${repo}#${number}`);
}

/** The deep link of a pull request on this origin. */
export const deepLinkPath = (ref: PullRef): string => `/github/${ref.repo}/pull/${ref.number}`;

/** What the sub-page of the pull request (`…/all`) lists, by its address (`?list=`); without it every link. The lists of
 *  one organization name it (`org`), and with it the workgroup (`wg`), the record (`record`) or the act (`act`)
 *  they belong to. */
export const LIST_KEY = 'list';
export const INVOLVED_LIST = 'involved';
/** Every task that took part in the pull request, of every workgroup of the organization or, where the address names one
 *  (`WITHOUT_KEY`), of all but that. */
export const OTHERS_LIST = 'tasks';
export const WITHOUT_KEY = 'without';
export const FINDINGS_LIST = 'findings';
export const RECORDS_LIST = 'records';
export const BLOCKERS_LIST = 'blockers';
export const PASSED_LIST = 'passed';
/** The act of a person `PASSED_LIST` is of. */
export const ACT_KEY = 'act';
/** The link `INVOLVED_LIST` is of where no pull request names it: its epoch and its tag, on the workgroup's list page. */
export const EPOCH_KEY = 'epoch';
export const TAG_KEY = 'tag';

/** A verified link of the pull request in a workgroup the user reads. */
export interface DeepLinkHit {
  readonly org: string;
  readonly link: PullLink;
  /** The user may write in the link's workgroup (prompts to its task, unlink). */
  readonly writer: boolean;
}

/** The responsible part of one organization that names the pull request. */
export interface DeepLinkTasks {
  readonly org: string;
  readonly responsible: Responsible;
}

/** An organization that could not be searched, with the code of why. */
export interface DeepLinkUnchecked {
  readonly org: string;
  readonly code: string;
}

export interface DeepLinkFound {
  /** Every verified link, newest first. */
  readonly hits: readonly DeepLinkHit[];
  /** Per organization whose answer names a task of the pull request, or more tasks than were read: who is responsible, who
   *  else took part. */
  readonly tasks: readonly DeepLinkTasks[];
  /** Links and rows that did not verify (never shown). */
  readonly unverified: number;
  /** Readable workgroups without a key of the browser yet: not searched. */
  readonly locked: number;
  readonly unchecked: readonly DeepLinkUnchecked[];
}

/** The workgroups of `org` the user reads by the verified log. */
function readableWgs(context: TasksContext, org: string): string[] {
  const { store } = context;
  const user = store.getState().me.userId;
  const log = orgEntry(store.getState().orgs, org).log;
  if (log === null || user === null) return [];
  return log.state
    .readableScopes(user)
    .filter(([scope]) => scope === WG)
    .map(([, id]) => id);
}

/** Whether the user may write in `wg` of `org`. */
function writes(context: TasksContext, org: string, wg: string): boolean {
  const { store } = context;
  const user = store.getState().me.userId;
  const log = orgEntry(store.getState().orgs, org).log;
  return log !== null && user !== null && log.state.canWriteWg(user, wg);
}

/** The verified log of `org`, verified first when the browser holds none yet; a code when it cannot be had. */
async function verified(context: TasksContext, org: string): Promise<string | null> {
  const known = () => orgEntry(context.store.getState().orgs, org);
  if (known().log === null && known().blocked === null) await context.refreshLog(org);
  const entry = known();
  if (entry.blocked !== null) return entry.blocked.code;
  return entry.log === null ? 'log_unverified' : null;
}

interface OrgFound {
  readonly hits: DeepLinkHit[];
  readonly responsible: Responsible | null;
  readonly unverified: number;
  readonly locked: number;
}

/** The pull request in one organization (module comment). */
async function findInOrg(context: TasksContext, org: string, ref: PullRef): Promise<OrgFound> {
  const wgs = readableWgs(context, org);
  const locked = wgs.filter((wg) => heldEpochs(context.store, org, wg).length === 0).length;
  const hits: DeepLinkHit[] = [];
  // the body of a link names the repository as it was called when the link was made
  const keep = (link: PullLink, names: readonly string[]): boolean => {
    const opened = link.code === null ? link.pull : null;
    if (opened === null || !names.some((repo) => pullKey({ ...ref, repo }) === pullKey(opened))) return false;
    hits.push({ org, link, writer: writes(context, org, link.wg) });
    return true;
  };
  const read = await readPull(context, org, ref);
  if (read === null) {
    // a hub without the one read: the links workgroup by workgroup, no responsible part
    let unverified = 0;
    const names = repoSpans(context.store, org, ref.repo).map(({ repo }) => repo);
    for (const wg of wgs) {
      for (const link of await findLinks(context, org, wg, ref)) if (!keep(link, names)) unverified += 1;
    }
    return { hits, responsible: null, unverified, locked };
  }
  for (const place of read.places) {
    const link = read.page.answers.get(placeKey(place.wg, place.epoch, place.tag))?.link;
    // a link that does not verify is counted by `responsibleOf`, which reads the same answers
    if (!isLinkRow(link)) continue;
    const opened = await openLink(context.store, org, place.wg, place.epoch, place.tag, link);
    if (placeHolds(place, opened.createdAt)) keep(opened, [place.span?.repo ?? ref.repo]);
  }
  const responsible = await responsibleOf(context, org, ref, read);
  return { hits, responsible, unverified: responsible.unverified, locked };
}

/**
 * The pull request `ref` over the organizations `orgs` of the user (module comment); a failure of one organization is
 * named in `unchecked` and never hides what the others answered.
 */
export async function findPull(context: TasksContext, ref: PullRef, orgs: readonly string[]): Promise<DeepLinkFound> {
  const hits: DeepLinkHit[] = [];
  const tasks: DeepLinkTasks[] = [];
  const unchecked: DeepLinkUnchecked[] = [];
  let unverified = 0;
  let locked = 0;
  for (const org of orgs) {
    let found: OrgFound;
    try {
      const code = await verified(context, org);
      if (code !== null) {
        unchecked.push({ org, code });
        continue;
      }
      found = await findInOrg(context, org, ref);
    } catch (error) {
      unchecked.push({ org, code: sendErrorCode(error) });
      continue;
    }
    hits.push(...found.hits);
    unverified += found.unverified;
    locked += found.locked;
    const named = found.responsible;
    if (named === null) continue;
    const { task, others } = named;
    // where tasks are missing the page says so: without one that verified it is not known that none took part
    if (task !== null || others.tasks.length > 0 || others.next !== null || others.truncated) {
      tasks.push({ org, responsible: named });
    }
  }
  // newest first (CONTRIBUTING "Dashboard lists"): the link made last leads; equal times keep their order
  hits.sort((a, b) => b.link.createdAt.localeCompare(a.link.createdAt));
  return { hits, tasks, unverified, locked, unchecked };
}
