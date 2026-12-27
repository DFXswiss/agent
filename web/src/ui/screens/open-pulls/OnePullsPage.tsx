// The one complete page "Pull Requests" of an organization (the owner's order of 2026-12-21, ADR-1516 section 9; the
// feature `pulls_one_page`): `/o/:org/pulls` shows every view of the open pull requests on one page, nothing on a
// sub-page of its own, top to bottom:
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
//    "should be 0" in the bad tone; `open_people` and `stale_people` of the workgroup's whole open list,
//    `loadFigures`), each person a choice of the filter; shown and read only while no person is chosen, because the
//    comparison of all persons makes no sense beside the figures of one;
// 5. the pull requests of the chosen workgroup (the address key `wg`, the default workgroup without it; the
//    workgroups the user reads as the tabs `Levels`): the five figures of the hub (`counts`: open, with a conflict,
//    not told or not read, auto-merge waiting, older than 24 hours with "should be 0"), each a button that sets its
//    filter on the list below and leads there;
// 6. GitHub's open pull requests per repository of the organization's setting (`#repos`): the hub's two figures and
//    every row of the setting with the link to the repository's page, and behind the (i) of its heading why its count
//    and the workgroup's "Open" may differ;
// 7. every open pull request of the setting's repositories (`#open`, `EveryOpenPull`, ADR-1516 section 10, the
//    owner's order of 2026-12-22): the hub's list of the feature and of the release pull requests, each with its total,
//    the hub's filters and orders, every row with its state, blockers and who acts next, "Load more" and "Load all";
//    with the age filter at the top it reads the page's age and shows no age control of its own;
// 8. the open pull requests linked to tasks of the workgroup (`#list`, `FullListSection`) with their actions, which
//    belong to a sealed link the hub cannot name by its pull request: search, filters, order and every row with its
//    actions (`PullRow`), "Load more" and "Load all";
// 9. the merged pull requests with reviews or fixes pending (`#obligations`), "Who worked on a pull request?"
//    (`InvolvedLookup`), the production release (`ReleaseCard`) and, for a writer, "Link a pull request".
//
// The workgroup's parts read the hub's open list and list of obligations of the workgroup, of the chosen person only
// (the query `person`, contracts/changes/PULLS-ONE-PAGE.md), each a list of its own in the store; the client counts
// nothing (CONTRIBUTING "The frontend shows what the database holds"). The page is the page that shows everything
// (`Page` with `fullList`, the owner's order in place of the calm overview of ADR-1516 section 4); its long lists stay
// windowed, each rendering at most `ONE_PAGE_MAX_ROWS` rows at once, so the stacked lists keep the page's element
// budget together (KOR-35), and bring further rows on request only (`byHand`), so the sections below them stay in
// place. An address with a section in its fragment (`#list`, `#people`, `#obligations`, `#repos`, `#open`; the former
// pages lead to the first four, `onePage.ts`) shows that section once the page stands, and so does every new address
// the person opens; a filter written into the address scrolls nothing.
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigationType, useParams } from 'react-router-dom';
import { SORT_KEY, withAddress } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { pullLabel } from '../../../core/pulls/address';
import { EveryOpenPull } from './EveryOpenPull';
import { loadFigures } from '../../../core/pulls/links';
import { AGE_FILTERS, AUTO_FILTERS, byAge, matchesFilters, needRank, STATE_FILTERS } from '../../../core/pulls/order';
import type { OpenCount } from '../../../core/repos/openCounts';
import { figuresKey, filteredListKey, linkList, type PullCounts, type StalePerson } from '../../../core/pulls/state';
import { TONE_TEXT } from '../../calm/tone';
import { useStore } from '../../hooks/useStore';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { Card } from '../../calm/Card';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListSection, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { type Figure, Overview } from '../../calm/Overview';
import { Page } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import { InvolvedLookup } from '../../pulls/Involved';
import { type LinkEntry, LinkError, linkKey, LinkRow, type Links, LinkState, useLinks } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { ReleaseCard } from '../../release/ReleaseCard';
import { Unlocking } from '../../unlock/Unlocking';
import { BUTTON } from '../members/ActionDialog';
import { sameValue } from '../members/lists';
import { Levels, type PullsScope, useLocked, usePullsScope } from '../pulls/parts';
import { FIGURE_RING, LinkControl } from '../pulls/PullsScreen';
import { OpenPullHistory } from './OpenPullHistory';
import {
  Empty,
  Heading,
  type OpenCountsRead,
  PersonBar,
  Read,
  ReadAt,
  useColumns,
  useOpenCounts,
  withPerson,
} from './OpenPullsScreen';
import { ONE_PAGE_MAX_ROWS, onePageAddress, sectionOf, WG_KEY } from './onePage';
import { AGE_KEY } from '../../../core/pulls/age';
import { ALL, PERSON_KEY } from '../../../core/pulls/filters';
import { pullsAgeFilterActive } from '../../../core/work/features';
import { AgeFilter } from './age';
import { PageDefaults, useAgeChoice, useNamedChoices, usePersonChoice } from './filters';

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

/** The filters of the list a figure sets (the keys of the address), and what each figure sets: "Open" clears them. With
 *  the age filter at the top (the feature `pulls_age_filter`) the key `age` is the page's and no figure sets it, and
 *  the figure "Older than 24 h" is gone (ADR-1516 section 11): `AGED_KEYS`, `AGED_FIGURES`. */
const TILE_KEYS = ['state', 'auto', 'age'] as const;
const AGED_KEYS = ['state', 'auto'] as const;
const FIGURES = ['open', 'conflict', 'untold', 'waiting', 'stale'] as const;
const AGED_FIGURES = ['open', 'conflict', 'untold', 'waiting'] as const;
const TILES: Readonly<Record<keyof PullCounts, Readonly<Partial<Record<(typeof TILE_KEYS)[number], string>>>>> = {
  open: {},
  conflict: { state: 'conflict' },
  untold: { state: 'untold' },
  waiting: { auto: 'waiting' },
  stale: { age: 'stale' },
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
 *  section, so it names none. */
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
  // until the signed-in user is known "Mine" names nobody, and no part of the page reads anything (`ready`)
  const { choice, person, ready } = usePersonChoice();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const { choice: ageChoice, age } = useAgeChoice();
  const named = useNamedChoices();
  const counts = useOpenCounts(org, person, age, ready);
  const found = usePullsScope(wg);
  useSectionScroll(found.kind === 'ready');
  // read at the page, so a workgroup that becomes known does not read the counts again
  const repos = <ReposSection org={org} read={counts} />;
  // every open pull request of the setting's repositories (part 7), its repository filter the setting's entries
  const settingRepos = useMemo(() => counts.answer?.repos.map((row) => row.repo) ?? [], [counts.answer]);
  // with the age filter at the top (the feature `pulls_age_filter`) the list takes the page's age and shows none of its
  // own (ADR-1516 section 11); off, it is the list of section 10 as it was
  const every = (
    <EveryOpenPull org={org} person={person} repos={settingRepos} ready={ready} {...(aged && { top: { age } })} />
  );
  return (
    <Page testId="open-pulls" fullList data={{ 'data-one-page': 'true' }}>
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
      {found.kind === 'ready' ? (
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

/** One sentence and "Show all" when nothing matches the chosen filters (`person`, `age`): the hub's totals of the
 *  setting's repositories (which are those of every open pull request as well) and of the workgroup's open list are
 *  zero, and its list of the merged ones is empty. Nothing while an answer is missing, after a failed read, while the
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
  const open = useStore((state) => linkList(state.pulls, filteredListKey(wg, person, age)!), app.store);
  const owed = useStore((state) => linkList(state.pulls, filteredListKey(wg, person, age, true)!), app.store);
  const { write } = useUrlFilters(PAGE_FILTERS);
  const found = counts.answer;
  const none =
    !locked &&
    found !== null &&
    (found.repos.length === 0 || (found.total === 0 && found.uncounted === 0)) &&
    open.status === 'ready' &&
    open.counts?.open === 0 &&
    owed.status === 'ready' &&
    owed.ids.length === 0 &&
    owed.nextCursor === null;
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

/** GitHub's open pull requests per repository of the organization's setting (module comment, part 6): the hub's two
 *  figures and every row of the setting, its rows in a frame of their own from `md`. */
function ReposSection({ org, read }: { readonly org: string; readonly read: OpenCountsRead }) {
  const { t, locale } = useI18n();
  const columns = useColumns(org);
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
          <>
            <Overview figures={figures(answer)} inline testId="open-pulls.overview" />
            <Card testId="open-pulls.repos">
              <ResponsiveTable<OpenCount>
                label={t('repos.open.label')}
                columns={columns}
                rows={answer.repos}
                getKey={(row) => row.repo}
                limit={answer.repos.length}
                capped
                listId="open-pulls.all"
                rowAttributes={(row) => ({ className: 'md:h-[52px]', 'data-repo': row.repo })}
                testId="open-pulls.table"
              />
            </Card>
          </>
        ))}
    </section>
  );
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
  const links = useLinks(org, wg, null, !locked && ready, false, person, age);
  const owed = useLinks(org, wg, null, !locked && ready, true, person, age);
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
          <Tiles counts={links.list.counts} />
        </Unlocking>
      </section>
      {repos}
      {every}
      {!locked && (
        <>
          <PullList scope={scope} links={links} />
          <Obligations scope={scope} links={owed} />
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
 *  page only while no person is chosen: every person with open pull requests in the hub's order, each with
 *  its open ones and those older than 24 hours ("should be 0" in the bad tone while there are any); a person's name
 *  chooses that person for the whole page, and the filter at the top resets the choice. The numbers are the hub's
 *  `open_people` and `stale_people` of the workgroup's whole open list (`loadFigures`); the client counts nothing. The
 *  choices are a shared list (`pulls.people`), all of them shown. */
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
  const key = figuresKey(wg, age);
  const list = useStore((found) => linkList(found.pulls, key), app.store);
  useEffect(() => {
    if (!locked) void loadFigures(app.tasks, org, wg, age);
  }, [app, org, wg, locked, age]);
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
  // without the hub's numbers (the feature `pulls_stale_by_person` off, an older hub) the filter at the top stays alone
  if (open === undefined || list.stalePeople === undefined) return null;
  const stale = new Map(list.stalePeople.map((entry) => [entry.person, entry.count]));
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
        const old = stale.get(entry.person) ?? 0;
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
        // every person in the shared table, its rows in a frame of their own from `md` (`capped`)
        <ResponsiveTable<StalePerson>
          label={t('pulls.one.people.label', { wg: scope.wgName(wg) })}
          columns={columns}
          rows={open}
          getKey={(entry) => entry.person}
          limit={open.length}
          capped
          listId="pulls.people"
          testId="pulls.one.people.table"
        />
      )}
    </div>
  );
}

/** The five figures of the hub (module comment, part 5); a figure is a button that sets its filter of the list (and
 *  clears the others), pressed while the list shows exactly its filter, and leads to the list. */
function Tiles({ counts }: { readonly counts: PullCounts | undefined }) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  // with the age filter at the top the figures leave the key `age` to it, and "Older than 24 h" is gone
  const aged = useStore(pullsAgeFilterActive, app.store);
  const keys: readonly (typeof TILE_KEYS)[number][] = aged ? AGED_KEYS : TILE_KEYS;
  const { values, write } = useUrlFilters(keys);
  const figure = (id: keyof PullCounts): Figure => {
    const sets = TILES[id];
    // the address names every key of `keys` ('' for one that is not set)
    const pressed = keys.every((key) => values[key]! === (sets[key] ?? ''));
    return {
      id,
      label: t(id === 'open' ? 'pulls.one.summary.open' : `pulls.summary.${id}`),
      ring: FIGURE_RING[id],
      value:
        counts === undefined ? (
          '–'
        ) : (
          <button
            type="button"
            className={FIGURE_BUTTON}
            aria-pressed={pressed}
            onClick={() => {
              write(
                { state: sets.state ?? null, auto: sets.auto ?? null, ...(!aged && { age: sets.age ?? null }) },
                'push',
              );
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

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

/** The whole list of the workgroup's open pull requests (module comment, part 8): while a filter, "Oldest first" or
 *  "Load all" is set, every page of the hub is read, so a figure above and its filtered list agree. */
function PullList({ scope, links }: { readonly scope: PullsScope; readonly links: Links }) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const { list, items, more } = links;
  const { app } = useAppEnv();
  // with the age filter at the top the hub filters the list by age (`links` is the list of the chosen age): the list's
  // own filter "Age" of before is gone, and the key `age` is the page's
  const aged = useStore(pullsAgeFilterActive, app.store);
  const [ageValue] = useQueryParam('age');
  const age = aged ? '' : ageValue;
  const [stateFilter] = useQueryParam('state');
  const [auto] = useQueryParam('auto');
  const [sort] = useQueryParam(SORT_KEY);
  const [all, setAll] = useState(false);
  const whole = all || [age, stateFilter, auto].some((value) => value !== '') || sort === 'oldest';
  useEffect(() => {
    if (whole && list.status === 'ready' && list.nextCursor !== null) more();
  }, [whole, list.status, list.nextCursor, more]);
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const matches = useCallback(
    (entry: LinkEntry, values: Readonly<Record<string, string>>): boolean =>
      matchesFilters(entry.link, aged ? { ...values, age: '' } : values),
    [aged],
  );
  const filters = useMemo(
    (): FilterDef[] => [
      ...(aged
        ? []
        : [
            {
              key: 'age',
              label: t('pulls.filter.age'),
              options: AGE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.age.${value}`) })),
            },
          ]),
      {
        key: 'state',
        label: t('pulls.filter.state'),
        options: STATE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.state.${value}`) })),
      },
      {
        key: 'auto',
        label: t('pulls.filter.auto'),
        options: AUTO_FILTERS.map((value) => ({ value, label: t(`pulls.filter.auto.${value}`) })),
      },
    ],
    [t, aged],
  );
  const sorts = useMemo(
    (): SortDef<LinkEntry>[] => [
      { id: 'need', label: t('pulls.sort.need'), compare: (a, b) => needRank(a.link) - needRank(b.link) },
      // the hub's order is newest first: a stable sort that compares nothing keeps it
      { id: 'newest', label: t('pulls.sort.newest'), compare: () => 0 },
      { id: 'oldest', label: t('pulls.sort.oldest'), compare: (a, b) => byAge(a.link, b.link) },
    ],
    [t],
  );
  // a failure after rows were loaded (a failed further page or new read) stands above them
  const failedAbove = list.status === 'error' && items.length > 0;
  const title = t('pulls.every.linked.title', { wg: scope.wgName(wg) });
  return (
    <FullListSection<LinkEntry>
      id="list"
      title={title}
      info={
        <Info topic={title} testId="pulls.all.info">
          {t('pulls.every.linked.intro')}
        </Info>
      }
      {...(failedAbove && { intro: <LinkError links={links} /> })}
      {...(list.nextCursor !== null &&
        !whole && {
          tools: (
            <button type="button" className={BUTTON} onClick={() => setAll(true)} data-testid="pulls.all.load-all">
              {t('pulls.one.list.all')}
            </button>
          ),
        })}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      filters={filters}
      sorts={sorts}
      listId="pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      text={searchText}
      matches={matches}
      ready={list.status === 'ready' || items.length > 0}
      empty={<LinkState links={links} empty={t('pulls.empty')} />}
      // the window of a heavy list on the one page, below the `PULLS_MAX_ROWS` of the list on a page of its own
      maxRows={ONE_PAGE_MAX_ROWS}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={more}
      byHand
      testId="pulls.all"
    />
  );
}

/** The merged pull requests whose reviews or fixes are pending (module comment, part 9; ADR-1153), which the open list
 *  never holds: the hub's list `state=obligation` of the workgroup, page by page. The search of the list above is
 *  the one search of the page (the fragment holds one search text, D-796-4): it takes these rows as well, and the
 *  section shows no second field for it. */
function Obligations({ scope, links }: { readonly scope: PullsScope; readonly links: Links }) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const { list, items } = links;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const title = t('pulls.obligations.title', { wg: scope.wgName(wg) });
  return (
    <FullListSection<LinkEntry>
      id="obligations"
      title={title}
      info={
        <Info topic={title} testId="pulls.obligations.info">
          {t('pulls.obligations.intro')}
        </Info>
      }
      {...(list.status === 'error' && items.length > 0 && { intro: <LinkError links={links} /> })}
      bar={false}
      // the shared list of the pull requests, as the obligations sub-page of before
      listId="pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      text={searchText}
      ready={list.status === 'ready' || items.length > 0}
      empty={<LinkState links={links} empty={t('pulls.obligations.empty')} />}
      // the window of a heavy list on the one page, below the 200 of a table
      maxRows={ONE_PAGE_MAX_ROWS}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={links.more}
      byHand
      testId="pulls.obligations"
    />
  );
}
