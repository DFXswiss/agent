// The overview of one pull request opened by its GitHub-shaped address (PR-DEEP-LINK, 06-web.md section 5.6b, a calm
// page of ADR-796): `/github/:owner/:repo/pull/:number` on this origin names the same pull request as the same path on
// github.com, and shows it inside the app, whatever organization the app has selected; its sub-page `.../all` lists
// every link.
//
// - The heading names the pull request (`owner/name#n` as the address spells it) with "Open on GitHub" (https only).
// - "Merge by the hub" is the first card, one per workgroup that links it (`MergeSections`); what follows is shown with
//   its first answer, so it does not jump.
// - "Merge after Review 1" per organization that keeps the pull request: whether an admin released it or its task, by
//   whom and when, with the admin's release and take-back (`merges/MergeAfter.tsx`, ADR-1153).
// - Its links in every organization and workgroup the user reads (`core/pulls/deeplink.ts` `findPull`), newest first,
//   each with its organization and workgroup (a link to that workgroup's pull requests) and the one row of a link
//   (`PullRow`: the state - also merged or closed as the hub keeps it -, the conflict state, the linked task, the
//   responsible person, the review verdict, auto-merge and the actions the user's rights allow): the first
//   `OVERVIEW_LIMIT` in the calm overview (`Overview`, `OverviewList`), then "Show all {n}" to the sub-page
//   (`PullDeepLinkAllScreen`, the shared `FullListPage` with the orders newest and oldest first).
// - For the release pull request `staging` -> `main` of DFXswiss/agent, the one release action of each workgroup where
//   the person may approve it (`release/ReleaseSection.tsx`, ADR-1821), whether a task links it or not: the first
//   `OVERVIEW_LIMIT`, then "Show all" to the sub-page with `?list=release` (`AllReleases`).
// - For an open release pull request `staging` -> `main` the states of its release review and security review with their
//   start (`release/ReleaseReviews.tsx`), also when no task links it. One read asks for them over every organization of
//   the user and names the workgroups of the person's grants for the release action; on every other pull request it finds
//   nothing, and nothing of it is shown. The first `OVERVIEW_LIMIT` organizations that keep the release, then "Show all"
//   with their total to the sub-page with `?list=reviews` (`release/ReleaseReviewsAll.tsx`).
// - Per organization that links it, what the platform's records say of it - the stored decision once served, the
//   reviews of its head, its tasks with their to-dos, the other records and the earlier heads (`records/
//   PullRecords.tsx`, docs/platform/pull-request-records.md "The page") - only while the hub has `pull_records` or
//   `task_todos` on; off, nothing of it is rendered or read. A pull request outside the core repositories shows its
//   head, counts, records and findings there only while the hub has `pull_records_all_repositories` on as well.
// - Per organization that links or names it, the notes of tasks about it (`records/PullNotes.tsx`, ADR-2925): class, head,
//   the author's task, time and text; without a note nothing is shown.
// - Per organization that names it, who is responsible and the first of the other tasks that took part
//   (`ResponsibleAnswer`), with "Show all {n}" to the sub-page with `?list=tasks` (`OthersAll`).
// - A pull request no task of a readable workgroup touched, and one the user has no access to, read the same: nothing
//   tells them apart, so the page never discloses that an inaccessible workgroup knows it.
// - What could not be searched is said in one line each, in the singular for one: links that did not verify,
//   workgroups still being unlocked, organizations whose read failed (with "Try again").
// - A malformed address (no owner, a name GitHub would not allow, a number that is no pull request number) is said in
//   the shared frame of the error pages (`ErrorLayout`) with its way into the app (`APP_START`, as "not available"
//   has it); nothing is read.
//
// In the DFX Work design: the page head with "Open on GitHub" as its tool, the links as the card table of the pull
// request lists (`PullRow` under `PullHead`: state and checks as rings, every action in the row's menu,
// the details in the row's dialog), each with its organization and workgroup above it, and one card per organization
// that names who is responsible.
//
// Nothing is kept across loads: every visit, reload and "Try again" reads anew.
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import type { StoreState } from '../../../core/store/store';
import { selectDirectory, selectTitle } from '../../../core/tasks/directory';
import { Link, useParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { formatNumber } from '../../../core/i18n';
import { pullKey, pullLabel, type PullRef, pullUrl } from '../../../core/pulls/address';
import {
  BLOCKERS_LIST,
  type DeepLinkFound,
  type DeepLinkHit,
  deepLinkPath,
  deepLinkRef,
  FINDINGS_LIST,
  findPull,
  INVOLVED_LIST,
  LIST_KEY,
  OTHERS_LIST,
  PASSED_LIST,
  RECORDS_LIST,
} from '../../../core/pulls/deeplink';
import { everythingQuery } from '../../../core/pulls/filters';
import type { PullBranches } from '../../../core/records/api';
import type { GrantPlace } from '../../../core/release/reviews';
import { CARD, CARD_SECTION, CARD_TITLE } from '../../calm/Card';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { useQueryParam } from '../../calm/useQuery';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { ciStartOn, mergeRequestsOn } from '../../../core/work/features';
import { CiStartSection } from '../../cistart/CiStartSection';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PullMergeAfter } from '../../merges/MergeAfter';
import { MergeRequestSection } from '../../merges/MergeRequestSection';
import { PassedAll } from '../../personacts/PassedAll';
import { PersonActs } from '../../personacts/PersonActs';
import { useOwnPlaces } from '../../personacts/useOwnPlaces';
import { type Granted, ReleaseReviews } from '../../release/ReleaseReviews';
import { ReleaseReviewsAll } from '../../release/ReleaseReviewsAll';
import {
  placesTotal,
  RELEASE_LIST,
  REVIEWS_LIST,
  type ReleasePlace,
  releasePlaceKey,
  ReleasePlaceRow,
  ReleaseSections,
  useReleasePlaces,
} from '../../release/ReleaseSection';
import { useOrgIds, useRelease } from '../../release/useRelease';
import { PullNotes } from '../../records/PullNotes';
import { PullRecords } from '../../records/PullRecords';
import { BlockersAll, FindingsAll, RecordsAll } from '../../records/RecordLists';
import type { RowProps } from '../../lists/WindowedList';
import { InvolvedAll } from '../../pulls/InvolvedAll';
import { OthersAll } from '../../pulls/OthersAll';
import { PullHead, PullRow } from '../../pulls/PullRow';
import { ResponsibleAnswer } from '../../pulls/Responsible';
import { useAppEnv } from '../../shell/context';
import { ERROR_LINK, ErrorLayout } from '../errors/ErrorLayout';
import { APP_START } from '../login/StartRedirect';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import { useDirectory } from '../tasks/hooks';
import '../../../core/i18n/lazy/pulls';

const LINK =
  'relative z-[1] inline-flex min-h-11 items-center text-blue-800 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const BUTTON = `${KIT_BUTTON} self-start`;

/** The state of the read; a failure is no state of its own: `findPull` names every organization it could not search in
 *  `unchecked` and never rejects. */
type Status = { readonly kind: 'loading' } | { readonly kind: 'ready'; readonly found: DeepLinkFound };

/** The pull request of the route, null for a malformed address. */
function useRoutePull(): PullRef | null {
  const { owner, repo, number } = useParams();
  return useMemo(() => deepLinkRef({ owner, repo, number }), [owner, repo, number]);
}

/** The overview of the route (module comment). */
export function PullDeepLinkScreen() {
  const ref = useRoutePull();
  if (ref === null) return <Invalid />;
  return (
    <Lookup key={pullKey(ref)} pull={ref} page={(pull, status, retry) => <Landing {...{ pull, status, retry }} />} />
  );
}

/** The sub-page of every link, with `?list=release` of every workgroup of the release action, or with `?list=reviews` of
 *  every organization with the reviews of the release (module comment). The lists of one organization: `?list=involved`
 *  every task that worked on it in a workgroup, `?list=tasks` every task that took part whatever its workgroup,
 *  `?list=records` every record of its earlier heads, `?list=findings`
 *  every finding of one review, `?list=blockers` everything its stored decision still misses and `?list=passed`
 *  everything one act of a person passed over. */
export function PullDeepLinkAllScreen() {
  const ref = useRoutePull();
  const [list] = useQueryParam(LIST_KEY);
  if (ref === null) return <Invalid />;
  if (list === RELEASE_LIST) return <AllReleases key={pullKey(ref)} pull={ref} />;
  if (list === REVIEWS_LIST) return <ReleaseReviewsAll key={pullKey(ref)} pull={ref} />;
  if (list === INVOLVED_LIST) return <InvolvedAll key={pullKey(ref)} pull={ref} />;
  if (list === OTHERS_LIST) return <OthersAll key={pullKey(ref)} pull={ref} />;
  if (list === RECORDS_LIST) return <RecordsAll key={pullKey(ref)} pull={ref} />;
  if (list === FINDINGS_LIST) return <FindingsAll key={pullKey(ref)} pull={ref} />;
  if (list === BLOCKERS_LIST) return <BlockersAll key={pullKey(ref)} pull={ref} />;
  if (list === PASSED_LIST) return <PassedAll key={pullKey(ref)} pull={ref} />;
  return <Lookup key={pullKey(ref)} pull={ref} page={(pull, status) => <AllLinks pull={pull} status={status} />} />;
}

/** A malformed address, in the frame of the error pages (module comment). */
function Invalid() {
  const { t } = useI18n();
  return (
    <ErrorLayout
      testId="deeplink.invalid"
      prefix="deeplink.invalid"
      title={t('pulls.deeplink.invalid.title')}
      body={t('pulls.deeplink.invalid.text')}
    >
      <Link className={ERROR_LINK} to={APP_START} data-testid="deeplink.home">
        {t('error-pages.home')}
      </Link>
    </ErrorLayout>
  );
}

/** The organization and workgroup of a link, the workgroup's name a link to its pull requests: all of them, because the
 *  linked one may be of any person and age. */
function Place({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const all = useStore(everythingQuery, app.store);
  const directory = useDirectory(org, true);
  const place = t('pulls.deeplink.place', {
    org: directory.orgName ?? t('pulls.deeplink.org.unnamed'),
    wg: directory.workgroups.get(wg) ?? t('pulls.wg.unnamed'),
  });
  return (
    <Link
      className={`${LINK} self-start text-sm [overflow-wrap:anywhere]`}
      to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/pulls${all}`}
      data-testid="deeplink.place"
      data-org={org}
      data-wg={wg}
    >
      {place}
    </Link>
  );
}

/** The name of an organization (for the responsible part of each organization). */
function OrgName({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  return (
    <h2 className={`${CARD_TITLE} [overflow-wrap:anywhere]`} data-testid="deeplink.org" data-org={org}>
      {directory.orgName ?? t('pulls.deeplink.org.unnamed')}
    </h2>
  );
}

/** One link: its organization and workgroup, then its row. */
function Hit({ item }: RowProps<DeepLinkHit>) {
  const { link } = item;
  return (
    <div
      className="flex min-w-0 flex-col gap-1"
      data-testid="deeplink.hit"
      data-org={item.org}
      data-wg={link.wg}
      data-task={link.taskId}
    >
      <Place org={item.org} wg={link.wg} />
      <PullRow org={item.org} link={link} writer={item.writer} showTask />
    </div>
  );
}

const hitKey = (hit: DeepLinkHit): string => `${hit.org} ${hit.link.wg} ${hit.link.epoch} ${hit.link.tag}`;

/** The hub's order of the links (newest first, as `findPull` gives them), and its reverse. */
const newest = (a: DeepLinkHit, b: DeepLinkHit): number => b.link.createdAt.localeCompare(a.link.createdAt);

/** A line of a count, in the singular for one. */
function useCountLine(): (key: string, count: number) => string {
  const { t, locale } = useI18n();
  return (key, count) => (count === 1 ? t(`${key}.one`) : t(key, { count: formatNumber(count, locale) }));
}

/** What could not be searched (module comment). */
function Notes({ found, onRetry }: { readonly found: DeepLinkFound; readonly onRetry?: () => void }) {
  const { t } = useI18n();
  const line = useCountLine();
  const { unverified, locked, unchecked } = found;
  return (
    <>
      {unverified > 0 && (
        <p className="text-sm text-amber-900" data-testid="deeplink.unverified">
          {line('pulls.deeplink.unverified', unverified)}
        </p>
      )}
      {locked > 0 && (
        <p role="status" className="text-sm text-gray-700" data-testid="deeplink.locked">
          {line('pulls.deeplink.locked', locked)}
        </p>
      )}
      {unchecked.length > 0 && (
        <div className="flex flex-col gap-2" role="alert" data-testid="deeplink.unchecked">
          <p className="text-sm text-red-800" data-codes={unchecked.map((item) => item.code).join(' ')}>
            {line('pulls.deeplink.unchecked', unchecked.length)}
          </p>
          {onRetry !== undefined && (
            <button type="button" className={BUTTON} onClick={onRetry} data-testid="deeplink.retry">
              {t('pulls.reload')}
            </button>
          )}
        </div>
      )}
    </>
  );
}

/** How long the page below "Merge by the hub" waits for the first answer of its cards at most. */
export const MERGE_WAIT_MS = 2000;

/** A card without its first answer by then: a fixed height, its content scrolls inside. */
const HELD_CARD = '[&>section]:h-80 [&>section]:shrink-0 [&>section]:overflow-y-auto [&>section>*]:shrink-0';

/** "Merge by the hub" once per organization and workgroup that links the pull request (ADR-1660: a queued merge names
 *  the workgroup of the task the pull request is linked to), only while the hub has the switch `merge_requests` on, and
 *  below it `children`, the rest of the page. The height of a card is known only with its first answer, so the rest
 *  loads meanwhile but is shown with that answer, at most `MERGE_WAIT_MS` later. A card without its answer by then keeps
 *  a fixed height from that moment on and scrolls inside: the rest never jumps. */
export function MergeSections({
  pull,
  hits,
  children,
}: {
  readonly pull: PullRef;
  readonly hits: readonly DeepLinkHit[];
  readonly children?: ReactNode;
}) {
  const { app } = useAppEnv();
  const on = useStore(mergeRequestsOn, app.store);
  // the workgroups whose card answered in time; a later answer changes nothing of the layout
  const [{ answered, late }, setWait] = useState<{ readonly answered: ReadonlySet<string>; readonly late: boolean }>(
    () => ({ answered: new Set(), late: false }),
  );
  const onAnswered = useCallback(
    (wg: string) => setWait((wait) => (wait.late ? wait : { answered: new Set(wait.answered).add(wg), late: false })),
    [],
  );
  useEffect(() => {
    const timer = window.setTimeout(() => setWait((wait) => ({ ...wait, late: true })), MERGE_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, []);
  const places = useMemo(() => {
    const seen = new Map<string, { readonly org: string; readonly wg: string }>();
    for (const hit of hits) seen.set(`${hit.org} ${hit.link.wg}`, { org: hit.org, wg: hit.link.wg });
    return [...seen.values()];
  }, [hits]);
  const waits = on && !late && places.some(({ wg }) => !answered.has(wg));
  return (
    <>
      {on &&
        places.map(({ org, wg }) => {
          const held = late && !answered.has(wg);
          return (
            <div
              key={`${org} ${wg}`}
              className={held ? `contents ${HELD_CARD}` : 'contents'}
              data-testid="deeplink.merge"
              data-held={held}
            >
              <MergeRequestSection org={org} wg={wg} repo={pull.repo} number={pull.number} onAnswered={onAnswered} />
            </div>
          );
        })}
      {/* no box of its own: the blocks keep the gaps of the page */}
      <div className={waits ? 'invisible contents' : 'contents'} data-testid="deeplink.rest" data-waits={waits}>
        {children}
      </div>
    </>
  );
}

/** "Heavy checks" once per organization and workgroup that links the pull request, only while the hub has the switch
 *  `ci_start_action` on (docs/platform/pull-request-records.md, "The comments end"). */
export function CiStartSections({ pull, hits }: { readonly pull: PullRef; readonly hits: readonly DeepLinkHit[] }) {
  const { app } = useAppEnv();
  const on = useStore(ciStartOn, app.store);
  const places = useMemo(() => {
    const seen = new Map<string, { readonly org: string; readonly wg: string }>();
    for (const hit of hits) seen.set(`${hit.org} ${hit.link.wg}`, { org: hit.org, wg: hit.link.wg });
    return [...seen.values()];
  }, [hits]);
  if (!on) return null;
  return (
    <>
      {places.map(({ org, wg }) => (
        <CiStartSection key={`${org} ${wg}`} org={org} wg={wg} repo={pull.repo} number={pull.number} />
      ))}
    </>
  );
}

function Found({
  pull,
  found,
  onRetry,
}: {
  readonly pull: PullRef;
  readonly found: DeepLinkFound;
  readonly onRetry: () => void;
}) {
  const { t, locale } = useI18n();
  const { hits, tasks } = found;
  const [branches, setBranches] = useState<PullBranches | null>(null);
  const [granted, setGranted] = useState<Granted | null>(null);
  const [own, setOwn] = useState<readonly GrantPlace[]>([]);
  return (
    <>
      {hits.length === 0 && tasks.length === 0 && (
        <p className="text-sm text-gray-800" data-testid="deeplink.none">
          {t('pulls.deeplink.none')}
        </p>
      )}
      {/* the first card of the page, above everything else */}
      <MergeSections pull={pull} hits={hits}>
        {/* whether an admin released the pull request or its task to merge after Review 1 (ADR-1153) */}
        <PullMergeAfter pull={pull} found={found} />
        {hits.length > 0 && (
          // the design's card table of the links (the columns of the pull request lists, `PullHead`)
          <section className={CARD} aria-label={t('pulls.deeplink.links')} data-testid="deeplink.links">
            <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-2 px-4 pt-4 pb-2">
              <h2 className={CARD_TITLE}>{t('pulls.deeplink.links')}</h2>
              <span className="font-mono text-xs text-gray-500">{formatNumber(hits.length, locale)}</span>
            </div>
            <div className="border-t border-gray-200 [&>section>div]:px-4 [&>section>div]:pb-2">
              <PullHead />
              <Overview total={hits.length} allTo={`${deepLinkPath(pull)}/all`} testId="deeplink.overview">
                <OverviewList
                  items={hits}
                  getKey={hitKey}
                  Row={Hit}
                  label={t('pulls.deeplink.links')}
                  framed={false}
                  testId="deeplink.list"
                />
              </Overview>
            </div>
          </section>
        )}
        {/* the records of the pull request and the to-dos of its tasks, behind `pull_records` and `task_todos` */}
        <PullRecords pull={pull} hits={hits} onBranches={setBranches} />
        {/* what tasks noted about the pull request (ADR-2925); no card without a note */}
        <PullNotes pull={pull} found={found} />
        <CiStartSections pull={pull} hits={hits} />
        <ReleaseSections pull={pull} granted={granted} own={own} />
        {/* what the person does with their own GitHub account, also past what the platform still misses */}
        <PersonActs pull={pull} onPlaces={setOwn} />
        <ReleaseReviews
          pull={pull}
          release={branches?.base === 'main' && branches.head === 'staging'}
          onPlaces={setGranted}
        />
        {tasks.map(({ org, responsible }) => (
          <section key={org} className={CARD_SECTION} data-testid="deeplink.tasks" data-org={org}>
            <OrgName org={org} />
            {/* the first of the other tasks that took part, whatever their workgroup; what did not verify is counted once
                below for the whole page */}
            <ResponsibleAnswer pull={pull} org={org} wg={null} found={{ ...responsible, unverified: 0 }} />
          </section>
        ))}
        <Notes found={found} onRetry={onRetry} />
      </MergeSections>
    </>
  );
}

/** The landing page: the heading, "Open on GitHub" and the overview of what was found. */
function Landing({
  pull,
  status,
  retry,
}: {
  readonly pull: PullRef;
  readonly status: Status;
  readonly retry: () => void;
}) {
  const { t } = useI18n();
  // the design's page: the head with "Open on GitHub" as its tool, the cards of what was found
  return (
    <Page
      head={
        <PageHead
          title={t('pulls.deeplink.title', { name: pullLabel(pull) })}
          testId="deeplink"
          tools={
            <a
              className={KIT_BUTTON}
              href={pullUrl(pull)}
              target="_blank"
              rel="noopener noreferrer"
              data-testid="deeplink.github"
            >
              {t('pulls.deeplink.github')}
            </a>
          }
        />
      }
      testId="deeplink.screen"
      data={{ 'data-pull': pullLabel(pull), 'data-status': status.kind }}
    >
      {status.kind === 'loading' ? (
        <p role="status" className="text-sm text-gray-700" data-testid="deeplink.loading">
          {t('pulls.deeplink.loading')}
        </p>
      ) : (
        <Found pull={pull} found={status.found} onRetry={retry} />
      )}
    </Page>
  );
}

const NO_HITS: readonly DeepLinkHit[] = [];
const NO_PLACES: readonly GrantPlace[] = [];

/** What the search of the sub-page matches per link (by `hitKey`): the names its row shows - the organization, the
 *  workgroup and the task's title as the store holds them (`Place`, `PullRow`) - and the task's number. Read from the
 *  store as one JSON array, so the selector's answer stays equal while no name changes. */
function useHitTexts(hits: readonly DeepLinkHit[]): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const select = useCallback(
    (state: StoreState): string =>
      // one JSON array of the texts: JSON escapes every character a name may hold, so no name can move a text onto
      // another link, and the selector's answer is one string that stays equal while no name changes
      JSON.stringify(
        hits.map((hit) => {
          const directory = selectDirectory(hit.org)(state);
          const row = state.tasks.tasks[hit.link.taskId];
          const title = row === undefined ? null : selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
          // a name the browser does not hold (yet) is no part of the text
          return [
            directory.orgName,
            directory.workgroups.get(hit.link.wg),
            title?.status === 'verified' ? title.text : null,
            row?.number === undefined ? null : `#${row.number}`,
          ]
            .filter((part): part is string => typeof part === 'string')
            .join(' ');
        }),
      ),
    [hits],
  );
  const encoded = useStore(select, app.store);
  return useMemo(() => {
    // one text per hit, in the order of `hits`: the selector wrote exactly these
    const texts = JSON.parse(encoded) as string[];
    return new Map(hits.map((hit, index) => [hitKey(hit), texts[index]!]));
  }, [hits, encoded]);
}

/** The sub-page of every link in the shared sub-page shell, with a search over the names its rows show. */
function AllLinks({ pull, status }: { readonly pull: PullRef; readonly status: Status }) {
  const { t } = useI18n();
  const sorts = useMemo<readonly SortDef<DeepLinkHit>[]>(
    () => [
      { id: 'newest', label: t('pulls.deeplink.all.sort.newest'), compare: newest },
      { id: 'oldest', label: t('pulls.deeplink.all.sort.oldest'), compare: (a, b) => newest(b, a) },
    ],
    [t],
  );
  const name = pullLabel(pull);
  const found = status.kind === 'ready' ? status.found : null;
  const hits = found?.hits ?? NO_HITS;
  const texts = useHitTexts(hits);
  // every hit the shell searches is one of `hits`, so the map holds its text
  const text = useCallback((hit: DeepLinkHit) => texts.get(hitKey(hit))!, [texts]);
  return (
    <FullListPage<DeepLinkHit>
      title={t('pulls.deeplink.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={hits}
      getKey={hitKey}
      Row={Hit}
      tableHead={<PullHead />}
      text={text}
      searchLabel={t('pulls.deeplink.all.search')}
      searchPlaceholder={t('pulls.deeplink.all.search')}
      sorts={sorts}
      ready={found !== null}
      testId="deeplink.all"
      intro={found !== null && <Notes found={found} />}
      empty={
        <p className="text-sm text-gray-700" data-testid="deeplink.all.empty" data-status={status.kind}>
          {t(found === null ? 'pulls.deeplink.loading' : 'pulls.deeplink.all.empty')}
        </p>
      }
    />
  );
}

/** One workgroup of the release action: its organization and name, then the action. */
function Release({ item }: RowProps<ReleasePlace>) {
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="release.all.place" data-wg={item.wg}>
      <Place org={item.org} wg={item.wg} />
      <ReleasePlaceRow item={item} />
    </div>
  );
}

/** What the search of the release sub-page matches per workgroup (by `releasePlaceKey`): the names its row shows, as
 *  `useHitTexts` reads them. */
function usePlaceTexts(places: readonly ReleasePlace[]): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const select = useCallback(
    (state: StoreState): string =>
      JSON.stringify(
        places.map(({ org, wg }) => {
          const directory = selectDirectory(org)(state);
          return [directory.orgName ?? '', directory.workgroups.get(wg) ?? ''].join(' ');
        }),
      ),
    [places],
  );
  const encoded = useStore(select, app.store);
  return useMemo(() => {
    const texts = JSON.parse(encoded) as string[];
    return new Map(places.map((place, index) => [releasePlaceKey(place), texts[index]!]));
  }, [places, encoded]);
}

/** The sub-page of every workgroup of the release action in the shared sub-page shell: in the order of the overview, or
 *  by name. The workgroups of the grants come ten at a time while scrolling; the names are sealed for the hub, so the
 *  order by name and the search read every further page first. Only the rows in the window ask for their grant. It lists
 *  nothing until the grants and the workgroups of the person's own act are read, and says that there is none only when
 *  no such read failed. */
function AllReleases({ pull }: { readonly pull: PullRef }) {
  const { t, locale } = useI18n();
  const grants = useRelease(pull, 'places');
  const own = useOwnPlaces(pull, useOrgIds());
  const granted = grants.last?.places;
  const ownPlaces = own.places ?? NO_PLACES;
  const loaded = grants.done && own.places !== null;
  const places = useReleasePlaces(pull, loaded ? (granted?.rows ?? NO_PLACES) : null, ownPlaces);
  const texts = usePlaceTexts(places);
  const text = useCallback((place: ReleasePlace) => texts.get(releasePlaceKey(place))!, [texts]);
  const sorts = useMemo<readonly SortDef<ReleasePlace>[]>(
    () => [
      { id: 'grant', label: t('pulls.deeplink.release.sort.grant'), compare: asGiven },
      { id: 'name', label: t('pulls.deeplink.release.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const query = useQueryParam(SEARCH_KEY)[0].trim();
  const [sort] = useQueryParam(SORT_KEY);
  // nothing of the grants is read on where the page lists none of them
  const paging = { ...grants.more, hasMore: places.length > 0 && grants.more.hasMore };
  const searching = query !== '';
  useWholeList(sorts, paging, searching);
  // the search says nothing of a list that is not whole
  const waits = searching && paging.hasMore;
  // the warning names no number: the page counts nothing itself (KONZEPT E-101)
  const failed = (grants.done && grants.answer === null) || own.failed.length > 0 || (waits && paging.failed);
  const total =
    granted === undefined ? null : placesTotal({ places: granted.rows, total: granted.total ?? null }, ownPlaces);
  const name = pullLabel(pull);
  return (
    <FullListPage<ReleasePlace>
      title={t('pulls.deeplink.release.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={places}
      getKey={releasePlaceKey}
      Row={Release}
      text={text}
      searchLabel={t('pulls.deeplink.release.search')}
      searchPlaceholder={t('pulls.deeplink.release.search')}
      sorts={sorts}
      byHub={{
        searched: true,
        narrowed: searching,
        asked: JSON.stringify([query, sort]),
        resting: false,
        // a list that may miss an organization has no total
        total: failed ? null : total,
        exact: true,
      }}
      ready={loaded && !waits && (places.length > 0 || !failed)}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      testId="release.all"
      intro={
        loaded &&
        failed && (
          <p role="alert" className="text-sm text-red-800" data-testid="release.all.failed">
            {t('pulls.deeplink.release.unread')}
          </p>
        )
      }
      empty={
        (!loaded || !failed) && (
          <p
            className="text-sm text-gray-700"
            data-testid="release.all.empty"
            data-status={loaded && !waits ? 'ready' : 'loading'}
          >
            {t(loaded && !waits ? 'pulls.deeplink.release.empty' : 'pulls.deeplink.loading')}
          </p>
        )
      }
    />
  );
}

/** Reads the pull request over every organization of the user (module comment) and renders the page with the read. */
function Lookup({
  pull,
  page,
}: {
  readonly pull: PullRef;
  readonly page: (pull: PullRef, status: Status, retry: () => void) => ReactNode;
}) {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  // the organizations as one text, so a new profile object with the same organizations reads nothing anew
  const orgs = meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
  // whether the organizations are known yet (the profile of `GET /v1/me`)
  const known = profile !== null;
  const [attempt, setAttempt] = useState(0);
  // the read the page shows: an answer counts only for the read it was asked for (the attempt and the organizations)
  const request = `${attempt} ${orgs}`;
  const [answer, setAnswer] = useState<{ readonly request: string; readonly found: DeepLinkFound } | null>(null);
  useEffect(() => {
    if (!known) return undefined;
    let live = true;
    void findPull(app.tasks, pull, orgs === '' ? [] : orgs.split(' ')).then((found) => {
      // an answer for an address or attempt left already is dropped
      if (live) setAnswer({ request, found });
    });
    return () => {
      live = false;
    };
  }, [app, pull, orgs, request, known]);
  const status: Status =
    known && answer !== null && answer.request === request
      ? { kind: 'ready', found: answer.found }
      : { kind: 'loading' };
  return page(pull, status, () => setAttempt((value) => value + 1));
}
