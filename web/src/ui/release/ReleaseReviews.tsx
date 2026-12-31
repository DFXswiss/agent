// The two reviews of a release on the page of its open pull request `staging` -> `main` (docs/a38.md, "Stage 3"): the
// rows "Release-Review" and "Security-Review", each with the hub's state for exactly the present head
// (`core/release/reviews.ts`) and, for a person with a live release grant, the button that starts it
// (`core/release/reviewStart.ts`).
//
// - The page of every pull request mounts it: a release opened by the automation has no task, so nothing the page reads
//   before says what it is. The hub's answer does.
// - It asks every organization of the person, whatever workgroup links the pull request and whether the hub merges by
//   itself; an organization that keeps no such release answers `404` and shows nothing. Several that keep it are told apart by
//   their name.
// - It reads on mount, on every live frame `pulls` of these organizations (a new release, a new head: the page shows it
//   at once), on every reconnect, when the page becomes visible again and after a start. Every `EVERY_MS` while visible it
//   also reads the organizations that did not answer `404`: a new release comes by the frame alone, so the timer never
//   hides that one was lost.
// - A failed read drops the older answer: the section says so and offers nothing until the next one. It says so only
//   where the page knows that it is a release, from the hub's row (`release`) or from an earlier answer; else it shows
//   nothing.
// - A row shows the state in words, the number of blocking findings, the time, the older head of an outdated result, and
//   the links to the task and the report. A finding itself is never shown.
// - A start that failed says its reason beside the button, which tries again; `exists` is no failure (another person was
//   faster), the read after it shows the running review. A read that shows the review running, passed or a newer run of
//   it answers the failure for good, for example after an answer that was lost.
// - The same answer names the workgroups where the person holds a live release grant (`start_in`). The page hands them to
//   the release action (`onPlaces`, `ReleaseSection.tsx`), which so needs no task that links the pull request, and which
//   shows nothing of a pull request that is no release.
// - Because of that the section draws ten organizations but reads every one: no other answer of the hub names those
//   workgroups together with whether the organization keeps the release, and none answers across organizations. An
//   organization left out would lose its grants for the release action.
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../core/account/session';
import { formatNumber } from '../../core/i18n';
import type { PullRef } from '../../core/pulls/address';
import { deepLinkPath, LIST_KEY } from '../../core/pulls/deeplink';
import {
  loadReport,
  loadReviews,
  type ReleaseReview,
  type ReleaseReviews as Answer,
  type ReviewState,
} from '../../core/release/reviews';
import { type ReviewFailed, type ReviewTarget, startReview, startTarget } from '../../core/release/reviewStart';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import type { RingKind } from '../calm/ring';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useFreshReload } from '../hooks/useFreshReload';
import { usePullChanges } from '../hooks/usePullChanges';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { REVIEWS_LIST } from './ReleaseSection';
import '../../core/i18n/lazy/pulls';
import '../../core/i18n/lazy/release';

/** How often the page reads the states again while it is visible, beside the live frames: the pace of the release
 *  overview beside it. */
const EVERY_MS = 30_000;
const BUTTON = `${KIT_BUTTON} disabled:opacity-50`;
const LINK = 'text-blue-800 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const RING: Readonly<Record<ReviewState, RingKind>> = {
  not_started: 'idle',
  running: 'work',
  passed: 'ok',
  failed: 'bad',
  unfinished: 'cancel',
  outdated: 'wait',
};
/** The hub's refusals of a start with a sentence of their own; every other failure says its catalog text. */
const REASONS: readonly string[] = ['no_grant', 'stale_head', 'stale_base', 'not_open', 'records_off'];

/** The newest read of one organization; `answer` null after a failed one, `kept` once one of its answers named the
 *  release. */
interface Read {
  readonly org: string;
  readonly answer: Answer | null;
  readonly kept: boolean;
}

const NO_READS: readonly Read[] = [];

/** What this page did about one review: its start runs, or failed for a reason; `run` is the run shown at the click. */
type Action =
  | { readonly kind: 'starting' }
  | { readonly kind: 'failed'; readonly code: string; readonly reason: string | null; readonly run: string };
type ByReview = Readonly<Record<string, Action | undefined>>;

const actionKey = (org: string, review: ReleaseReview): string => `${org} ${review.type}`;

/** The run a review shows: its time, and its task where the person reads that. */
const runOf = ({ at, task }: ReleaseReview): string => `${at} ${task?.id}`;

/** The actions without the failures that `reads` answer (module comment). */
function unanswered(actions: ByReview, reads: readonly Read[]): ByReview {
  const left = { ...actions };
  for (const { org, answer } of reads)
    for (const review of answer?.reviews ?? []) {
      const key = actionKey(org, review);
      const action = left[key];
      if (action?.kind !== 'failed') continue;
      if (review.state === 'running' || review.state === 'passed' || runOf(review) !== action.run) delete left[key];
    }
  return left;
}

/** The reads of the organizations `orgs` (`useOrgIds`) that keep the pull request, the read itself, and what this page
 *  did about the reviews. */
function useReviews(pull: PullRef, orgs: string | null) {
  const { app } = useAppEnv();
  // null until every organization answered once
  const [reads, setReads] = useState<readonly Read[] | null>(null);
  const [actions, setActions] = useState<ByReview>({});
  const changes = usePullChanges(orgs);
  // the organizations that named the release (module comment)
  const kept = useRef(new Set<string>());
  // the reads asked, and the one shown: an older answer that arrives late never replaces a newer one, and a new frame
  // never takes away the answer that is on its way
  const asked = useRef(0);
  const shown = useRef(0);
  // the organizations whose newest answer was a `404`, which the timer leaves out (module comment). It starts no read
  // while the newest one is under way, so its smaller answer never takes the place of a whole one; an older read that
  // still hangs holds nothing up, since its answer counts no more
  const absent = useRef<ReadonlySet<string>>(new Set());
  const read = useCallback(
    async (timed: boolean) => {
      if (orgs === null || (timed && shown.current < asked.current)) return NO_READS;
      asked.current += 1;
      const mine = asked.current;
      const none = new Set(timed ? absent.current : []);
      const asks = orgs.split(' ').filter((org) => org !== '' && !none.has(org));
      const found: Read[] = [];
      await Promise.all(
        asks.map(async (org) => {
          try {
            const answer = await loadReviews(app.tasks, org, pull);
            if (answer === null) {
              none.add(org);
              return;
            }
            kept.current.add(org);
            found.push({ org, answer, kept: true });
          } catch {
            found.push({ org, answer: null, kept: kept.current.has(org) });
          }
        }),
      );
      if (mine > shown.current) {
        shown.current = mine;
        absent.current = none;
        // in the order of the organizations, whichever answered first
        setReads(found.sort((a, b) => orgs.indexOf(a.org) - orgs.indexOf(b.org)));
        setActions((old) => unanswered(old, found));
      }
      return found;
    },
    [app, pull, orgs],
  );
  const reload = useCallback(() => read(false), [read]);
  // no answer for another pull request or other organizations counts any more
  useEffect(
    () => () => {
      shown.current = asked.current;
    },
    [reload],
  );
  useEffect(() => void reload(), [reload, changes]);
  useFreshReload(app.store, () => void reload(), EVERY_MS, { timed: () => void read(true) });
  return { reads, reload, actions, setActions };
}

/** A workgroup where the person holds a live release grant (module comment). */
export interface GrantPlace {
  readonly org: string;
  readonly wg: string;
}

/** Tells `onPlaces` the workgroups the hub's answers name: once every organization answered or failed, also when there
 *  is none, then whenever they changed. A failed read says nothing about them: those of the organization's last answer
 *  stay. */
function usePlaces(
  reads: readonly Read[] | null,
  onPlaces: ((places: readonly GrantPlace[]) => void) | undefined,
): void {
  const known = useRef<ReadonlyMap<string, readonly string[]>>(new Map());
  const told = useRef<string | null>(null);
  useEffect(() => {
    if (reads === null) return;
    known.current = new Map(
      reads.map(({ org, answer }) => [org, answer?.start_in ?? known.current.get(org) ?? []] as const),
    );
    const places = [...known.current].flatMap(([org, wgs]) => wgs.map((wg): GrantPlace => ({ org, wg })));
    const text = JSON.stringify(places);
    if (text === told.current) return;
    told.current = text;
    onPlaces?.(places);
  }, [reads, onPlaces]);
}

/** The IDs of the person's organizations as one text, so a new profile object with the same organizations reads nothing
 *  anew; null while the page does not know them yet. */
export function useOrgIds(): string | null {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  if (profile === null) return null;
  return meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
}

/** The workgroups of the person's grants for the release alone, for the list page of the release action, which shows no
 *  reviews: the same read. `places` is null until every organization answered or failed; `failed` names the
 *  organizations whose newest read failed. */
export function useGrantPlaces(pull: PullRef): {
  readonly places: readonly GrantPlace[] | null;
  readonly failed: readonly string[];
} {
  const { reads } = useReviews(pull, useOrgIds());
  const [places, setPlaces] = useState<readonly GrantPlace[] | null>(null);
  usePlaces(reads, setPlaces);
  return { places, failed: (reads ?? NO_READS).filter((read) => read.answer === null).map((read) => read.org) };
}

/** The reviews of the release per organization that shows them, null before every organization answered once; `unread`:
 *  a read of an organization that keeps the release failed; `reload` reads every one again. `release` says that the
 *  hub's row names the pull request as `staging` -> `main`. */
export function useReleaseReviews(pull: PullRef, release: boolean) {
  const { app } = useAppEnv();
  const { reads: answered, reload, actions, setActions } = useReviews(pull, useOrgIds());
  const reads = answered ?? NO_READS;
  const start = async (org: string, answer: Answer, review: ReleaseReview, target: ReviewTarget) => {
    const key = actionKey(org, review);
    setActions((old) => ({ ...old, [key]: { kind: 'starting' } }));
    let failed: Action | undefined;
    try {
      await startReview(app.tasks, { org, answer, review, target });
    } catch (caught) {
      const { code, reason } = caught as ReviewFailed;
      failed = { kind: 'failed', code, reason, run: runOf(review) };
    }
    // also after a refusal: it says that the hub knows more than the page shows
    const found = await reload();
    setActions((old) => unanswered({ ...old, [key]: failed }, found));
  };
  const known = release || reads.some((read) => read.kept);
  const unread = known && reads.some((read) => read.answer === null);
  // a closed pull request has no reviews to start or to wait for; only a start that still runs or was refused is said,
  // so the section stays in place between the read after a refusal and its reason
  const shown = reads.flatMap(({ org, answer }): OrgRows[] => {
    if (answer === null) return [];
    const rows = answer.reviews.map((review): Row => {
      const target = startTarget(answer, review);
      return {
        org,
        pull,
        repo: answer.repo,
        review,
        action: actions[actionKey(org, review)],
        onStart: target === null ? null : () => void start(org, answer, review, target),
      };
    });
    return answer.open || rows.some((row) => row.action !== undefined) ? [{ org, answer, rows }] : [];
  });
  return { reads: answered, shown, unread, reload };
}

/** The section of the reviews (module comment); nothing for a pull request that is no open release. `onPlaces` takes the
 *  workgroups of the person's grants (one function for the life of the page). */
export function ReleaseReviews({
  pull,
  release,
  onPlaces,
}: {
  readonly pull: PullRef;
  readonly release: boolean;
  readonly onPlaces?: (places: readonly GrantPlace[]) => void;
}) {
  const { t } = useI18n();
  const { reads, shown, unread, reload } = useReleaseReviews(pull, release);
  usePlaces(reads, onPlaces);
  if (!unread && shown.length === 0) return null;
  return (
    <section className={CARD_SECTION} aria-label={t('release.reviews.title')} data-testid="release.reviews">
      <h2 className={CARD_TITLE}>{t('release.reviews.title')}</h2>
      {shown.length === 1 && <OrgReviews {...shown[0]!} />}
      {/* several organizations told apart by their name, the first ten; the list page shows every one */}
      {shown.length > 1 && (
        <Overview
          more={shown.length > OVERVIEW_LIMIT}
          allTo={`${deepLinkPath(pull)}/all`}
          filters={{ [LIST_KEY]: REVIEWS_LIST }}
          testId="release.reviews.orgs"
        >
          <OverviewList
            items={shown}
            getKey={orgKey}
            Row={OrgItem}
            label={t('release.reviews.title')}
            framed={false}
            testId="release.reviews.orgs.list"
          />
        </Overview>
      )}
      <ReviewNotes shown={shown} unread={unread} onRetry={() => void reload()} />
    </section>
  );
}

/** What holds for the reviews shown: a read that failed with "Try again", a base nobody knows yet, and what the release
 *  gate counts. */
export function ReviewNotes({
  shown,
  unread,
  onRetry,
}: {
  readonly shown: readonly OrgRows[];
  readonly unread: boolean;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      {unread && (
        <div role="alert" className="flex flex-col gap-2 text-sm text-red-800" data-testid="release.reviews.unread">
          <p className="m-0">{t('release.reviews.unread')}</p>
          <button
            type="button"
            className={`${BUTTON} self-start`}
            onClick={onRetry}
            data-testid="release.reviews.unread.retry"
          >
            {t('release.reviews.retry')}
          </button>
        </div>
      )}
      {shown.some(({ answer }) => answer.open && answer.base_sha === null) && (
        <p className="m-0 text-sm text-gray-700" data-testid="release.reviews.no_base">
          {t('release.reviews.no_base')}
        </p>
      )}
      {shown.some(({ answer }) => answer.open) && (
        <p className="m-0 text-sm text-gray-700" data-testid="release.reviews.gate">
          {t('release.reviews.gate')}
        </p>
      )}
    </>
  );
}

/** One organization that keeps the release, with its two reviews. */
export interface OrgRows {
  readonly org: string;
  readonly answer: Answer;
  readonly rows: readonly Row[];
}

export const orgKey = (item: OrgRows): string => item.org;

/** The reviews of one organization; `named` with its name, where there are several. */
function OrgReviews({ org, rows, named = false }: OrgRows & { readonly named?: boolean }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="release.reviews.org" data-org={org}>
      {named && <OrgName org={org} />}
      <OverviewList
        items={rows}
        getKey={rowKey}
        Row={ReviewRow}
        label={t('release.reviews.title')}
        testId="release.reviews.list"
      />
    </div>
  );
}

export function OrgItem({ item }: RowProps<OrgRows>) {
  return <OrgReviews {...item} named />;
}

function OrgName({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { orgName } = useDirectory(org, true);
  return (
    <h3 className="m-0 text-sm font-medium text-gray-800 [overflow-wrap:anywhere]">
      {orgName ?? t('pulls.deeplink.org.unnamed')}
    </h3>
  );
}

interface Row {
  readonly org: string;
  readonly pull: PullRef;
  /** The repository as the hub spells it. */
  readonly repo: string;
  readonly review: ReleaseReview;
  readonly action: Action | undefined;
  /** Null where the hub offers no start. */
  readonly onStart: (() => void) | null;
}

const rowKey = (row: Row): string => row.review.type;

function ReviewRow({ item }: RowProps<Row>) {
  const { t, locale } = useI18n();
  const { org, pull, repo, review, action, onStart } = item;
  const { type, state, findings, at, head_sha: head, task } = review;
  const name = t(`release.reviews.type.${type}`);
  const starting = action?.kind === 'starting';
  const failed = action?.kind === 'failed' ? action : null;
  const label = starting ? 'starting' : failed === null ? 'start' : 'retry';
  return (
    <div
      className="flex min-w-0 flex-col gap-2 py-1 text-sm text-gray-800"
      data-testid="release.reviews.row"
      data-type={type}
      data-state={state}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-1 basis-56 flex-col gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
            <span className="font-medium text-gray-900">{name}</span>
            <StateLabel
              label={t(`release.reviews.state.${state}`)}
              ring={RING[state]}
              code={state}
              testId="release.reviews.state"
            />
            {(state === 'failed' || state === 'outdated') && findings !== null && (
              <span data-testid="release.reviews.findings" data-count={findings}>
                {t('release.reviews.findings', { count: formatNumber(findings, locale) })}
              </span>
            )}
          </div>
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
            {at !== null && <TimeLabel at={Date.parse(at)} testId="release.reviews.at" />}
            {state === 'outdated' && head !== null && (
              <span>
                {t('release.reviews.head')}{' '}
                <a
                  className={`${LINK} font-mono text-xs`}
                  href={`https://github.com/${repo}/commit/${head}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={head}
                  data-testid="release.reviews.head"
                >
                  {head.slice(0, 12)}
                </a>
              </span>
            )}
            {task !== null && (
              <Link
                className={LINK}
                to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task.id)}`}
                data-testid="release.reviews.task"
              >
                {t('release.reviews.task')}
              </Link>
            )}
            <ReportLink org={org} pull={pull} review={review} />
          </div>
        </div>
        {(onStart !== null || starting) && (
          <button
            type="button"
            className={BUTTON}
            disabled={starting}
            onClick={onStart ?? undefined}
            data-testid="release.reviews.start"
            data-step={label}
          >
            {t(`release.reviews.${label}`, { name })}
          </button>
        )}
      </div>
      {failed !== null && <Failure code={failed.code} reason={failed.reason} />}
    </div>
  );
}

/** Why the start failed, in words. */
function Failure({ code, reason }: { readonly code: string; readonly reason: string | null }) {
  const { t, error } = useI18n();
  return (
    <div
      role="alert"
      className="flex min-w-0 flex-col gap-1 text-red-800 [overflow-wrap:anywhere]"
      data-testid="release.reviews.failed"
      data-code={code}
      data-reason={reason ?? ''}
    >
      <p className="m-0">{t('release.reviews.failed')}</p>
      <p className="m-0">
        {reason !== null && REASONS.includes(reason) ? t(`release.reviews.reason.${reason}`) : error(code).title}
      </p>
    </div>
  );
}

/** The link to the report of the recorded result; nothing while it is not known or cannot be opened here. */
function ReportLink({
  org,
  pull,
  review,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly review: ReleaseReview;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { type, record_id: record } = review;
  const [task, wg] = [review.task?.id, review.task?.wg_id];
  const [found, setFound] = useState<{ readonly record: string; readonly url: string | null } | null>(null);
  // read once per record: a record and its text never change
  useEffect(() => {
    if (record === null || task === undefined || wg === undefined) return undefined;
    let live = true;
    loadReport(app.tasks, org, pull, { type, record_id: record, task: { id: task, wg_id: wg } }).then(
      (url) => live && setFound({ record, url }),
      // the row stands without the link: its state and its task say the same
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, org, pull, type, record, task, wg]);
  if (found === null || found.record !== record || found.url === null) return null;
  return (
    <a className={LINK} href={found.url} target="_blank" rel="noopener noreferrer" data-testid="release.reviews.report">
      {t('release.reviews.report')}
    </a>
  );
}
