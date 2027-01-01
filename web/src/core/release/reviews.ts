// The two reviews of a release pull request `staging` -> `main` as the hub states them for every organization of the
// person that keeps it, and the workgroups of the person's live grants for it: `GET /v1/me/release-reviews?repo=&number=`,
// each list ten at a time with its total, null for the moment in which the hub counts it anew. The hub derives each
// state for exactly the present head and decides who may start a review; the page shows its answer and counts nothing.
// Two empty lists say that the pull request is no release an organization of the person keeps: the page then shows
// nothing. An answer of another form is refused as a whole (`unavailable`), never shown in part. `reviewStart.ts` starts a review; `loadReport` finds the link to its report.
//
// No clear field of the hub names a report: the sealed text of the release record does, in one line `Report: <URL>`
// (docs/platform/pull-request-records.md, "How a release is recorded"). The browser opens that text from the events of
// the task's workgroup (`records/sealed.ts`); without access, without the line, or with a URL outside GitHub there is
// no link.
import { HubError } from '../net/signedFetch';
import { appendRows, countedTotal, type ListPage, PREVIEW } from '../org/pages';
import { readRecord } from '../records/api';
import { isSha, isTime, isUuid, MAX_RELEASE_FINDINGS, RELEASE_TYPES, type ReleaseType } from '../records/model';
import { readReleaseTexts, type TextContext } from '../records/sealed';
import { isRecord } from '../registry';
import type { PullRef } from '../pulls/address';

export const REVIEW_STATES = ['not_started', 'running', 'passed', 'failed', 'unfinished', 'outdated'] as const;
export type ReviewState = (typeof REVIEW_STATES)[number];

export interface ReleaseReview {
  readonly type: ReleaseType;
  readonly state: ReviewState;
  /** Whether the caller may start it now (a live release grant, and a state that offers a start). */
  readonly can_start: boolean;
  /** Blocking findings of the recorded result; null without one. */
  readonly findings: number | null;
  readonly at: string | null;
  /** The head of the run or result shown; an older one than the pull request's while `outdated`. */
  readonly head_sha: string | null;
  readonly task: { readonly id: string; readonly wg_id: string } | null;
  readonly record_id: string | null;
  readonly from_sha: string | null;
  /** The earlier run a security review adds to; its task is null for a person who reads neither it nor may start. */
  readonly builds_on: { readonly task_id: string | null; readonly head_sha: string } | null;
}

export interface ReleaseReviews {
  /** The repository as the hub spells it, sent back unchanged with a start. */
  readonly repo: string;
  readonly number: number;
  readonly open: boolean;
  readonly head_sha: string;
  /** The commit of `main`; null while the hub does not know it, and then no review can start. */
  readonly base_sha: string | null;
  /** The workgroups a review may be started in, the hub's choice first. */
  readonly start_in: readonly string[];
  readonly reviews: readonly ReleaseReview[];
}

const orNull = <T>(value: unknown, is: (value: unknown) => value is T): value is T | null =>
  value === null || is(value);

const isTask = (value: unknown): value is { id: string; wg_id: string } =>
  isRecord(value) && isUuid(value.id) && isUuid(value.wg_id);

const isBuildsOn = (value: unknown): value is { task_id: string | null; head_sha: string } =>
  isRecord(value) && orNull(value.task_id, isUuid) && isSha(value.head_sha);

const isFindings = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= MAX_RELEASE_FINDINGS;

function isReview(value: unknown): value is ReleaseReview {
  if (!isRecord(value) || typeof value.can_start !== 'boolean') return false;
  if (!(REVIEW_STATES as readonly unknown[]).includes(value.state)) return false;
  if (!orNull(value.findings, isFindings) || !orNull(value.at, isTime) || !orNull(value.head_sha, isSha)) return false;
  if (!orNull(value.task, isTask) || !orNull(value.record_id, isUuid)) return false;
  if (!orNull(value.from_sha, isSha) || !orNull(value.builds_on, isBuildsOn)) return false;
  // a result that did not pass names its number, one that passed has none; an outdated one names its head
  if (value.state === 'failed' && value.findings === null) return false;
  if (value.state === 'passed' && value.findings !== null && value.findings !== 0) return false;
  return value.state !== 'outdated' || value.head_sha !== null;
}

function isReviews(value: unknown, ref: PullRef): value is ReleaseReviews {
  if (!isRecord(value) || typeof value.repo !== 'string' || value.repo.toLowerCase() !== ref.repo.toLowerCase())
    return false;
  if (value.number !== ref.number || typeof value.open !== 'boolean') return false;
  if (!isSha(value.head_sha) || !orNull(value.base_sha, isSha)) return false;
  if (!Array.isArray(value.start_in) || !value.start_in.every(isUuid)) return false;
  // each of the two kinds exactly once
  const reviews: unknown = value.reviews;
  return (
    Array.isArray(reviews) &&
    reviews.length === RELEASE_TYPES.length &&
    reviews.every(isReview) &&
    RELEASE_TYPES.every((type) => reviews.some((review: ReleaseReview) => review.type === type))
  );
}

/** The reviews of one organization that keeps the release. */
export interface OrgReviews extends ReleaseReviews {
  readonly org_id: string;
}

/** A workgroup where the person holds a live release grant for the release. */
export interface GrantPlace {
  readonly org: string;
  readonly wg: string;
}

/** The organizations that keep the release with their reviews, those where it is open first, and the workgroups of the
 *  person's grants, the one of the production target first: each as far as it is read, with the hub's total. */
export interface ReleaseAnswer {
  readonly reviews: ListPage<OrgReviews>;
  readonly places: ListPage<GrantPlace>;
}
export type ReleasePart = keyof ReleaseAnswer;

const none = { rows: [], nextBefore: null, truncated: false, total: 0 };
export const NO_RELEASE: ReleaseAnswer = { reviews: none, places: none };

const unavailable = (): HubError => new HubError('unavailable', 200);

/** One page of a list of the answer `body`, whose fields for it start with `prefix`; each row through `row`, which
 *  answers null for another form. */
function pageOf<T>(body: unknown, key: ReleasePart, prefix: string, row: (value: unknown) => T | null): ListPage<T> {
  const given = isRecord(body) ? body : {};
  const [list, next, named] = [given[key], given[`${prefix}next_before`], given[`${prefix}total`]];
  const total = countedTotal(named);
  if (!Array.isArray(list) || total !== named || !(next === null || typeof next === 'string')) throw unavailable();
  const rows = list.map((value: unknown) => {
    const found = row(value);
    if (found === null) throw unavailable();
    return found;
  });
  return { rows, nextBefore: next, truncated: false, total };
}

const reviewsPage = (body: unknown, prefix: string, ref: PullRef): ListPage<OrgReviews> =>
  pageOf(body, 'reviews', prefix, (value) => {
    if (!isRecord(value) || !isUuid(value.org_id) || !isReviews(value, ref)) return null;
    const { reviews } = value;
    // in the order of `RELEASE_TYPES`
    const ordered = RELEASE_TYPES.map((type) => reviews.find((review) => review.type === type)!);
    return { ...value, org_id: value.org_id, reviews: ordered };
  });

const placesPage = (body: unknown, prefix: string): ListPage<GrantPlace> =>
  pageOf(body, 'places', prefix, (value) =>
    isRecord(value) && isUuid(value.org_id) && isUuid(value.wg_id) ? { org: value.org_id, wg: value.wg_id } : null,
  );

const ask = (context: Pick<TextContext, 'client'>, ref: PullRef, more: Readonly<Record<string, string>> = {}) => {
  const query = new URLSearchParams({ repo: ref.repo, number: String(ref.number), limit: String(PREVIEW), ...more });
  return context.client.request('GET', `/v1/me/release-reviews?${query.toString()}`);
};

/** `loaded` with its next page behind it. */
const joined = <T>(loaded: ListPage<T>, next: ListPage<T>, id: (row: T) => string): ListPage<T> => ({
  ...next,
  rows: appendRows(loaded.rows, next.rows, id),
});

/** `answer` with the next page of its list `part`. */
export async function loadFurther(
  context: Pick<TextContext, 'client'>,
  ref: PullRef,
  answer: ReleaseAnswer,
  part: ReleasePart,
): Promise<ReleaseAnswer> {
  const before = answer[part].nextBefore;
  if (before === null) return answer;
  const body = await ask(context, ref, { part, before });
  return part === 'reviews'
    ? { ...answer, reviews: joined(answer.reviews, reviewsPage(body, '', ref), (row) => row.org_id) }
    : { ...answer, places: joined(answer.places, placesPage(body, ''), (row) => `${row.org} ${row.wg}`) };
}

/** The release pull request `ref` over every organization of the person; of the list `part` its first `pages` pages. */
export async function loadRelease(
  context: Pick<TextContext, 'client'>,
  ref: PullRef,
  part: ReleasePart = 'reviews',
  pages = 1,
): Promise<ReleaseAnswer> {
  const body = await ask(context, ref);
  let answer: ReleaseAnswer = {
    reviews: reviewsPage(body, 'reviews_', ref),
    places: placesPage(body, 'places_'),
  };
  for (let read = 1; read < pages && answer[part].nextBefore !== null; read += 1)
    answer = await loadFurther(context, ref, answer, part);
  return answer;
}

/** The first URL prefix a report may have: a report is filed in a repository on GitHub. */
const GITHUB = 'https://github.com/';
const REPORT_LINE = /^Report: (\S+)[ \t]*$/gm;

/** The report the record's `texts` name: the one GitHub URL of their lines `Report: <URL>`; null without one, with a
 *  URL of another host, or when they name different ones. */
export function reportOf(texts: readonly string[]): string | null {
  const urls = new Set(
    texts.flatMap((text) => [...text.replaceAll('\r\n', '\n').matchAll(REPORT_LINE)].map((match) => match[1]!)),
  );
  if (urls.size !== 1) return null;
  const [url] = urls as unknown as [string];
  // the parsed address decides, not the text: `https://github.com/` with a backslash or a user part is another host
  return url.startsWith(GITHUB) && URL.canParse(url) && new URL(url).href.startsWith(GITHUB) ? url : null;
}

/** The link to the report of the recorded result `review` of the pull request `ref`, or null (module comment). */
export async function loadReport(
  context: TextContext,
  org: string,
  ref: PullRef,
  review: Pick<ReleaseReview, 'type' | 'record_id' | 'task'>,
): Promise<string | null> {
  const { record_id, task } = review;
  if (record_id === null || task === null) return null;
  const record = await readRecord(context, org, record_id);
  // the texts are looked for in the workgroup of the task the hub names, so the record must be that task's; its pull
  // request may be another release of the same head, whose result counts for the commit
  if (record.release?.type !== review.type || record.task_id !== task.id) return null;
  return reportOf(await readReleaseTexts(context, org, task.wg_id, ref.repo, record));
}
