// The one page "Pull Requests" of an organization (the owner's orders of 2026-12-21 and 2026-12-26, ADR-1516 sections 9
// and 12; the feature `pulls_one_page`): `/o/:org/pulls` shows every view of the open pull requests, each list with its
// first ten entries and one link "Show all {n}" to its list page, top to bottom:
//
// 1. the heading with the time of the newest read (`Heading`, `ReadAt`);
// 2. the page's one filter "Responsible person" at the very top (`PersonBar`, the address key `person`), and behind the
//    (i) of its row the sentence what it filters - the chart, the figures, the repositories, the list and the merged
//    ones, not the lookup, the link and the release; beside it the filter "Age" (section 11). An address that names no
//    person and no age means "Mine" and "> 24h" (`filters.ts`), so everybody starts with their own pull requests older
//    than 24 hours; an address with `#people` or with "No task" (`otask=none`) that names no person means "All", so it
//    shows what it promises; the controls show that choice, the address stays as it was opened, and "All" is written
//    as `all`;
// 3. directly below the filter, on every width, with every choice and in every state, the chart of the open pull
//    requests over time with its range switch (`OpenPullHistory`): nothing stands between the two; directly below the
//    chart, when nothing matches the filters, one sentence with "Show all" (`NothingMatches`);
// 4. the hub's numbers of the chosen workgroup per person (`PersonCounts`, `#people`: open and older than 24 hours,
//    "should be 0" in the bad tone), the first ten persons in the hub's order, each a choice of the filter; shown and
//    read only while no person is chosen, because the comparison of all persons makes no sense beside the figures of one;
// 5. the pull requests of the chosen workgroup (the address key `wg`, the default workgroup without it; the
//    workgroups the user reads as the tabs `Levels`): the five figures of the hub (`counts`: open, with a conflict,
//    not told or not read, auto-merge waiting, older than 24 hours with "should be 0"), each a button that sets its
//    filter on the list below and leads there; the chart, the repositories and the lists of every open pull request
//    ask for the chosen person in this workgroup, and every link of the page keeps it;
// 6. GitHub's open pull requests per repository (`#repos`: the setting's, the core ones and every other of a GitHub
//    owner with an active webhook, `OpenPullsScreen`): the hub's two figures and the first ten repositories in its
//    order, each the link to the repository's page, how many the hub cannot read, and behind the (i) of its heading why
//    its count and the workgroup's "Open" may differ;
// 7. every open pull request of these repositories (`#open`, `EveryOpenPull`, ADR-1516 section 10): the first
//    ten feature and the first ten release pull requests with the hub's totals, filters and orders; with the age filter
//    at the top it reads the page's age and shows no age control of its own;
// 8. the open pull requests linked to tasks of the workgroup (`#list`, `LinkedPreview`) with their actions, which
//    belong to a sealed link the hub cannot name by its pull request;
// 9. the merged pull requests with reviews or fixes pending (`#obligations`), "Who worked on a pull request?"
//    (`InvolvedLookup`), the production release (`ReleaseCard`) and, for a writer, "Link a pull request".
//
// Every list asks the hub for ten entries and the total of the whole list, already filtered and ordered; the client
// counts nothing (CONTRIBUTING "The frontend shows what the database holds"). An address with a section in its fragment
// (`#list`, `#people`, `#obligations`, `#repos`, `#open`) shows that section once the page stands, and so does every new
// address the person opens; a filter written into the address scrolls nothing.
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useNavigationType, useParams } from 'react-router-dom';
import { addressWith, SEARCH_KEY, SORT_KEY, withAddress } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { AGE_KEY } from '../../../core/pulls/age';
import { ALL, PERSON_KEY } from '../../../core/pulls/filters';
import { type LinkQuery, linkSearch, queryKey } from '../../../core/pulls/queries';
import { linkList, type OpenFigure, type PullCounts, type StalePerson } from '../../../core/pulls/state';
import type { OpenCount } from '../../../core/repos/openCounts';
import type { StoreState } from '../../../core/store/store';
import { pullsAgeFilterActive } from '../../../core/work/features';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Page } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TONE_TEXT } from '../../calm/tone';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { InvolvedLookup } from '../../pulls/Involved';
import { useLinkQuery } from '../../pulls/useLinkQuery';
import { ReleaseCard } from '../../release/ReleaseCard';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { BUTTON } from '../members/ActionDialog';
import { Levels, type PullsScope, useLocked, usePullsScope } from '../pulls/parts';
import { FIGURE_RING, LinkControl } from '../pulls/PullsScreen';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { AgeFilter } from './age';
import { EveryOpenPull } from './EveryOpenPull';
import { PageDefaults, useAgeChoice, useNamedChoices, usePersonChoice } from './filters';
import { LINK_FILTER_KEYS, LinkedPreview, ObligationsPreview, usePreviewQueries } from './LinkedPulls';
import { onePageAddress, sectionOf, WG_KEY } from './onePage';
import { OpenPullHistory } from './OpenPullHistory';
import {
  allReposPath,
  Empty,
  Heading,
  type OpenCountsRead,
  PersonBar,
  Read,
  ReadAt,
  Unreadable,
  useColumns,
  useOpenCounts,
  withPerson,
} from './OpenPullsScreen';

/** The keys of the two filters of the whole page. */
const PAGE_FILTERS = [PERSON_KEY, AGE_KEY];

const H2 = 'min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]';
const CHIP =
  // a 44 px target also for a short name below `md`
  'inline-flex min-h-11 min-w-11 flex-wrap items-center justify-center gap-x-2 rounded-full border border-gray-300 bg-white px-3 ' +
  'text-sm text-gray-900 hover:border-gray-400 focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700 md:min-h-8';
const SECTION = 'flex min-w-0 scroll-mt-4 flex-col gap-4';
const FIGURE_BUTTON =
  'text-left after:absolute after:inset-0 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** The filters of the list a figure sets (the keys of the address), and what each figure sets: "Open" clears them.
 *  "Older than 24 h" sets none: the hub filters its list by an age only with the age filter at the top (the feature
 *  `pulls_age_filter`), and then that figure is gone (ADR-1516 section 11): `AGED_FIGURES`. */
const FIGURES = ['open', 'conflict', 'untold', 'waiting', 'stale'] as const;
const AGED_FIGURES = ['open', 'conflict', 'untold', 'waiting'] as const;
const TILES: Readonly<
  Record<Exclude<OpenFigure, 'stale'>, Readonly<Partial<Record<(typeof LINK_FILTER_KEYS)[number], string>>>>
> = {
  open: {},
  conflict: { state: 'conflict' },
  untold: { state: 'untold' },
  waiting: { auto: 'waiting' },
};

/** Shows the section named in the fragment once the page stands, and again for every address opened later (a link, the
 *  way back); an address written in place (a filter, a search) scrolls nothing. */
function useSectionScroll(ready: boolean): void {
  const { hash, key } = useLocation();
  const type = useNavigationType();
  const done = useRef<string | null>(null);
  useEffect(() => {
    if (!ready || done.current === key) return;
    const first = done.current === null;
    done.current = key;
    if (!first && type === 'REPLACE') return;
    const section = sectionOf(hash);
    if (section !== null) document.getElementById(section)?.scrollIntoView?.({ block: 'start' });
  }, [ready, key, hash, type]);
}

/** The scope of a workgroup with the address of the one page: a workgroup's tab (`Levels`, the one caller on the page)
 *  leads to the page of that workgroup and names the chosen person and age (`useNamedChoices`); the page shows every
 *  section, so it names none. The list pages keep their addresses (`list`). */
function onePageScope(scope: PullsScope, person: string, age: string): PullsScope {
  const search = withPerson('', person, age);
  return { ...scope, path: (id) => onePageAddress(scope.org, id, search, '', null) };
}

/** The page with its defaults: "Mine" and "> 24h" while the address names no person and no age (`filters.ts`). */
export function OnePullsPage() {
  return (
    <PageDefaults.Provider value>
      <Complete />
    </PageDefaults.Provider>
  );
}

function Complete() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { app } = useAppEnv();
  const [wg] = useQueryParam(WG_KEY);
  const [searched] = useQueryParam(SEARCH_KEY);
  const section = sectionOf(useLocation().hash);
  // a search is the linked list's, or the merged ones' where the address leads to them: one that leads to another
  // section stays on the page
  const searchPage = section === 'obligations' ? section : section === null || section === 'list' ? 'all' : null;
  // until the signed-in user is known "Mine" names nobody, and no part of the page reads anything (`ready`)
  const { choice, person, ready } = usePersonChoice();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const { choice: ageChoice, age } = useAgeChoice();
  const named = useNamedChoices();
  const counts = useOpenCounts(org, person, age, ready, OVERVIEW_LIMIT);
  const found = usePullsScope(wg);
  useSectionScroll(found.kind === 'ready');
  // read at the page, so a workgroup that becomes known does not read the counts again
  const repos = <ReposSection org={org} read={counts} />;
  // with the age filter at the top (the feature `pulls_age_filter`) the list takes the page's age and shows none of its
  // own (ADR-1516 section 11); off, it is the list of section 10 as it was
  const every = <EveryOpenPull org={org} person={person} ready={ready} {...(aged && { top: { age } })} />;
  return (
    <Page testId="open-pulls" data={{ 'data-one-page': 'true' }}>
      <header className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <Heading org={org} />
        <ReadAt at={counts.readAt} />
      </header>
      {/* the one filter of the whole page, at the very top, and the chart it filters directly below it: nothing may
          stand between the two, so what the filter filters is said behind the (i) of its row */}
      {/* with the feature `pulls_age_filter` the filter "Age" stands beside it (ADR-1516 section 11) and acts on the same
          parts; the one (i) names both */}
      <PersonBar
        org={org}
        hint={t(aged ? 'pulls.one.filters.hint' : 'pulls.one.person.hint')}
        {...(aged && { aside: <AgeFilter /> })}
      />
      <OpenPullHistory org={org} />
      {/* directly below the chart, so the chart keeps its place directly below the filter */}
      {found.kind === 'ready' && ready && (choice !== '' || ageChoice !== '') && (
        <NothingMatches scope={found.scope} person={person} age={age} counts={counts} />
      )}
      {/* the comparison of all persons only while none is chosen; its section stands before the hub's numbers do, so an
          address with `#people` finds it, and takes no gap of the page (`PAGE`) while it is empty */}
      {found.kind === 'ready' && choice === '' && (
        <div id="people" className="min-w-0 scroll-mt-4 empty:-mt-4 md:empty:-mt-6">
          <PersonCounts key={found.scope.wg} scope={found.scope} age={age} />
        </div>
      )}
      {found.kind === 'ready' && ready && searched !== '' && searchPage !== null ? (
        <SearchedList scope={found.scope} page={searchPage} text={searched} />
      ) : found.kind === 'ready' ? (
        <Workgroup
          key={found.scope.wg}
          scope={onePageScope(found.scope, named.person, named.age)}
          person={person}
          age={age}
          ready={ready}
          repos={repos}
          every={every}
        />
      ) : (
        <>
          <p
            className="text-sm text-gray-600"
            data-testid={`pulls.${found.kind === 'loading' ? 'screen.loading' : 'not-found'}`}
          >
            {t(found.kind === 'loading' ? 'pulls.screen.loading' : 'pulls.not-found')}
          </p>
          {repos}
          {every}
        </>
      )}
    </Page>
  );
}

/** The way on of an address with a search text (`#q=`, a link from before the list pages): the search stands on the list
 *  page of the workgroup's linked pull requests, with the address's filters, order, person and age, or on that of the
 *  merged ones, which has the person and the age only (as the links of the two previews). */
function SearchedList({
  scope,
  page,
  text,
}: {
  readonly scope: PullsScope;
  readonly page: 'all' | 'obligations';
  readonly text: string;
}) {
  const { values } = useUrlFilters(LINK_FILTER_KEYS);
  const [sort] = useQueryParam(SORT_KEY);
  const named = useNamedChoices();
  const kept = {
    ...(page === 'all' && { ...values, [SORT_KEY]: sort }),
    [PERSON_KEY]: named.person,
    [AGE_KEY]: named.age,
    [SEARCH_KEY]: text,
  };
  return <Navigate to={addressWith(scope.list(scope.wg, page), kept)} replace />;
}

/** The list of `query` in the store, as another part of the page reads it. */
const listOf = (wg: string, query: LinkQuery | null) => (state: StoreState) =>
  linkList(state.pulls, query === null ? '' : queryKey(wg, linkSearch(query)));

/** One sentence and "Show all" when nothing matches the chosen filters (`person`, `age`): the hub's totals of the
 *  counted repositories (which are those of every open pull request as well), of the workgroup's open list and of its
 *  merged ones are zero. Nothing while an answer is missing, after a failed read, while the
 *  workgroup is locked and while the hub has no current count of a repository. "Show all" names both filters as `all` in
 *  one entry of the history and leaves the focus on the filter. The component reads nothing: it takes the answers the
 *  parts below asked for. */
function NothingMatches({
  scope,
  person,
  age,
  counts,
}: {
  readonly scope: PullsScope;
  readonly person: string | null;
  readonly age: string | null;
  readonly counts: OpenCountsRead;
}) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const { org, wg } = scope;
  const locked = useLocked(org, wg);
  const aged = useStore(pullsAgeFilterActive, app.store);
  const queries = usePreviewQueries(person, age, !locked);
  const open = useStore(listOf(wg, queries.open), app.store);
  const owed = useStore(listOf(wg, queries.owed), app.store);
  const { write } = useUrlFilters(PAGE_FILTERS);
  const found = counts.answer;
  const none =
    found !== null &&
    (found.repos.length === 0 || (found.total === 0 && found.uncounted === 0)) &&
    open.status === 'ready' &&
    // the figure takes neither "State" nor "Auto-merge": every open pull request of the chosen person and age
    open.counts?.open === 0 &&
    owed.status === 'ready' &&
    owed.total === 0;
  if (!none) return null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2" role="status" data-testid="pulls.one.nothing">
      <p className="text-sm text-gray-700">{t('pulls.one.nothing')}</p>
      <button
        type="button"
        className={BUTTON}
        onClick={() => {
          write({ [PERSON_KEY]: ALL, ...(aged && { [AGE_KEY]: ALL }) }, 'push');
          focusPersonFilter();
        }}
        data-testid="pulls.one.nothing.all"
      >
        {t('pulls.one.nothing.all')}
      </button>
    </div>
  );
}

/** GitHub's open pull requests per repository (module comment, part 6): the hub's two figures, the first ten
 *  repositories in its order (those of the setting first) and how many it cannot read. */
function ReposSection({ org, read }: { readonly org: string; readonly read: OpenCountsRead }) {
  const { t, locale } = useI18n();
  const columns = useColumns(org);
  const named = useNamedChoices();
  const answer = read.answer;
  const figures = (found: NonNullable<OpenCountsRead['answer']>): Figure[] => [
    {
      id: 'total',
      label: t('pulls.one.repos.total'),
      value: found.total === null ? t('repos.ci.absent') : formatNumber(found.total, locale),
    },
    {
      id: 'uncounted',
      label: t('repos.open.figure.uncounted'),
      value: formatNumber(found.uncounted, locale),
      ...(found.uncounted > 0 && { tone: 'warn' as const }),
    },
  ];
  return (
    <section id="repos" aria-labelledby="repos-title" className={SECTION} data-testid="open-pulls.section">
      <div className="flex min-w-0 items-center gap-x-1">
        <h2 id="repos-title" className={H2} data-testid="open-pulls.section.title">
          {t('pulls.one.repos.title')}
        </h2>
        <Info topic={t('pulls.one.repos.title')} testId="open-pulls.section.info">
          {t('pulls.one.repos.info')}
          {t('pulls.one.differ')}
        </Info>
      </div>
      <Read read={read} />
      {answer !== null &&
        (answer.repos.length === 0 ? (
          <Empty />
        ) : (
          <Overview
            figures={figures(answer)}
            inline
            // an answer to a read of the first ones names the number of all (`loadOpenCounts`)
            total={answer.reposTotal!}
            allTo={allReposPath(org, named.person, named.age, named.wg)}
            testId="open-pulls.overview"
          >
            <Card testId="open-pulls.repos">
              <ResponsiveTable<OpenCount>
                label={t('repos.open.label')}
                columns={columns}
                rows={answer.repos}
                getKey={(row) => row.repo}
                rowAttributes={(row) => ({ className: 'md:h-[52px]', 'data-repo': row.repo })}
                testId="open-pulls.table"
              />
            </Card>
          </Overview>
        ))}
      {answer !== null && <Unreadable counts={answer} to={allReposPath(org, named.person, named.age, named.wg)} />}
    </section>
  );
}

/** The hub's figures of `scope` (the workgroup, the person and the age), which no filter of the list changes: while the
 *  list of another filter is read the last ones stay, so the figure somebody pressed keeps its place and the focus. */
function useKeptCounts(counts: PullCounts | undefined, scope: string): PullCounts | undefined {
  const [kept, setKept] = useState<{ readonly scope: string; readonly counts: PullCounts } | null>(null);
  if (counts !== undefined && (kept?.counts !== counts || kept.scope !== scope)) setKept({ scope, counts });
  return counts ?? (kept?.scope === scope ? kept.counts : undefined);
}

/** The parts of the chosen workgroup (module comment, parts 5, 8 and 9), with the repositories (`repos`) and every open
 *  pull request (`every`) between the figures and the workgroup's list. */
function Workgroup({
  scope,
  person,
  age,
  ready,
  repos,
  every,
}: {
  readonly scope: PullsScope;
  readonly person: string | null;
  /** False while the chosen person is not known yet: nothing is read. */
  readonly ready: boolean;
  /** The chosen age (the query `age`, null for "All" and while the feature `pulls_age_filter` is off). */
  readonly age: string | null;
  readonly repos: ReactNode;
  readonly every: ReactNode;
}) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens
  const queries = usePreviewQueries(person, age, !locked && ready);
  const links = useLinkQuery(org, wg, queries.open);
  const counts = useKeptCounts(links.list.counts, `${wg} ${person ?? ''} ${age ?? ''}`);
  const owed = useLinkQuery(org, wg, queries.owed);
  const name = scope.wgName(wg);
  return (
    <>
      <section
        id="workgroup"
        aria-labelledby="workgroup-title"
        className={SECTION}
        data-testid="pulls.screen"
        data-wg={wg}
      >
        <div className="flex min-w-0 items-center gap-x-1">
          <h2 id="workgroup-title" className={H2} data-testid="pulls.one.title">
            {t('pulls.one.wg.title', { wg: name })}
          </h2>
          <Info topic={t('pulls.one.wg.title', { wg: name })} testId="pulls.info">
            {t('pulls.one.wg.info')}
          </Info>
        </div>
        <Levels scope={scope} />
        <Unlocking org={org} wg={wg}>
          <Tiles counts={counts} />
        </Unlocking>
      </section>
      {repos}
      {every}
      {!locked && (
        <>
          <LinkedPreview scope={scope} links={links} />
          <ObligationsPreview scope={scope} links={owed} />
          <Card title={t('pulls.involved.lookup')} testId="pulls.lookup">
            <div className="px-4 pb-4">
              <InvolvedLookup org={org} wg={wg} />
            </div>
          </Card>
          {/* the entry of the one-step production release, also without an open release pull request */}
          <ReleaseCard org={org} wg={wg} />
          {/* a link is sealed with the key of the workgroup's current epoch: only once the workgroup is unlocked */}
          {writer && (
            <Card title={t('pulls.link.title')} testId="pulls.one.link">
              <div className="px-4 pb-4">
                <LinkControl scope={scope} />
              </div>
            </Card>
          )}
        </>
      )}
    </>
  );
}

/** Moves the focus to the filter "Responsible person" at the top of the page, which now holds the choice: a choice
 *  removes the numbers per person, and with them the link that had the focus. The filter is a select, or a searched
 *  field when there are more than ten choices (`PickerSelect`); its chip carries the same key and is neither. */
const focusPersonFilter = (): void =>
  document
    .querySelector<HTMLElement>(`[data-testid="open-pulls.person"] :is(select, input)[data-key="${PERSON_KEY}"]`)
    ?.focus();

/** The hub's numbers of the chosen workgroup per person (module comment, part 4), directly below the chart and on the
 *  page only while no person is chosen: the first ten persons with open pull requests in the hub's order, each with
 *  its open ones and those older than 24 hours ("should be 0" in the bad tone while there are any); a person's name
 *  chooses that person for the whole page, and the filter at the top resets the choice. The numbers are the hub's
 *  (`open_people`) of the workgroup's whole open list; the client counts nothing. */
function PersonCounts({
  scope,
  age,
}: {
  readonly scope: PullsScope;
  /** The chosen age (ADR-1516 section 11): the numbers per person are those of the pull requests older than it. */
  readonly age: string | null;
}) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const { org, wg } = scope;
  const locked = useLocked(org, wg);
  const location = useLocation();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  // with the age filter the numbers follow the chosen age, and "older than 24 h" leaves the choices
  const aged = useStore(pullsAgeFilterActive, app.store);
  // only the numbers per person are wanted: one row of the open list, which the page does not show
  const { list } = useLinkQuery(org, wg, locked ? null : { age, limit: 1, people: OVERVIEW_LIMIT }, false);
  // the choice keeps the page's age, named in the address with the person
  const { age: namedAge } = useNamedChoices();
  const to = useCallback(
    (chosen: string) => {
      const next = withAddress(location, { [PERSON_KEY]: chosen, ...(namedAge !== '' && { [AGE_KEY]: namedAge }) });
      return `${location.pathname}${next.search}${next.hash}`;
    },
    [location, namedAge],
  );
  const open = list.openPeople;
  // without the hub's numbers (the feature `pulls_stale_by_person` off) the filter at the top stays alone
  if (open === undefined) return null;
  const all: readonly Column<StalePerson>[] = [
    {
      id: 'person',
      header: t('pulls.stale.people.person'),
      cell: (entry) => (
        <Link
          className={CHIP}
          to={to(entry.person)}
          onClick={focusPersonFilter}
          data-testid="pulls.one.person"
          data-person={entry.person}
        >
          <span className="font-medium [overflow-wrap:anywhere]">{personName(t, directory, entry.person)}</span>
        </Link>
      ),
    },
    {
      id: 'open',
      header: t('pulls.one.summary.open'),
      align: 'end',
      cell: (entry) => (
        <span className="tabular-nums text-gray-700" data-testid="pulls.one.person.open">
          {t('pulls.one.people.open', { count: formatNumber(entry.count, locale) })}
        </span>
      ),
    },
    {
      id: 'stale',
      header: t('pulls.summary.stale'),
      align: 'end',
      cell: (entry) => {
        const old = entry.stale ?? 0;
        return (
          <span
            className={`tabular-nums ${TONE_TEXT[old > 0 ? 'bad' : 'neutral']}`}
            data-tone={old > 0 ? 'bad' : 'neutral'}
            data-testid="pulls.one.person.stale"
          >
            {t('pulls.one.people.stale', { count: formatNumber(old, locale) })}
            {old > 0 && ` · ${t('pulls.one.people.goal')}`}
          </span>
        );
      },
    },
  ];
  const columns = aged ? all.filter((column) => column.id !== 'stale') : all;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="pulls.one.people">
      <span className="text-xs text-gray-600">{t('pulls.one.people.label', { wg: scope.wgName(wg) })}</span>
      {open.length === 0 ? (
        <p className="text-sm text-gray-600" data-testid="pulls.people.empty">
          {t('pulls.one.people.none')}
        </p>
      ) : (
        <Overview
          total={list.openPeopleTotal ?? null}
          allTo={scope.list(wg, 'people')}
          filters={{ [AGE_KEY]: namedAge }}
          testId="pulls.one.people.overview"
        >
          <ResponsiveTable<StalePerson>
            label={t('pulls.one.people.label', { wg: scope.wgName(wg) })}
            columns={columns}
            rows={open}
            getKey={(entry) => entry.person}
            testId="pulls.one.people.table"
          />
        </Overview>
      )}
    </div>
  );
}

/** The five figures of the hub (module comment, part 5); a figure is a button that sets its filter of the list (and
 *  clears the others), pressed while the list shows exactly its filter, and leads to the list. */
function Tiles({ counts }: { readonly counts: PullCounts | undefined }) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const { values, write } = useUrlFilters(LINK_FILTER_KEYS);
  const figure = (id: OpenFigure): Figure => {
    const sets = id === 'stale' ? null : TILES[id];
    // the address names every key of the filters ('' for one that is not set)
    const pressed = sets !== null && LINK_FILTER_KEYS.every((key) => values[key]! === (sets[key] ?? ''));
    return {
      id,
      label: t(id === 'open' ? 'pulls.one.summary.open' : `pulls.summary.${id}`),
      ring: FIGURE_RING[id],
      value:
        counts === undefined ? (
          '–'
        ) : sets === null ? (
          formatNumber(counts[id], locale)
        ) : (
          <button
            type="button"
            className={FIGURE_BUTTON}
            aria-pressed={pressed}
            onClick={() => {
              write({ state: sets.state ?? null, auto: sets.auto ?? null }, 'push');
              document.getElementById('list')?.scrollIntoView?.({ block: 'start' });
            }}
            data-testid={`pulls.summary.link.${id}`}
          >
            {formatNumber(counts[id], locale)}
          </button>
        ),
      // a conflict and a pull request older than 24 hours need a person; the latter should never be there at all
      ...((id === 'conflict' || id === 'stale') && counts !== undefined && counts[id] > 0 && { tone: 'bad' as const }),
      ...(id === 'stale' && { hint: t('pulls.summary.stale.goal') }),
    };
  };
  return <Overview figures={(aged ? AGED_FIGURES : FIGURES).map(figure)} testId="pulls.summary" />;
}
