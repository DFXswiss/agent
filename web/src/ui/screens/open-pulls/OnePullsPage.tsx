// The one complete page "Pull Requests" of an organization (the owner's order of 2026-12-21, ADR-1516 section 9; the
// feature `pulls_one_page`): `/o/:org/pulls` shows every view of the open pull requests on one page, nothing on a
// sub-page of its own, top to bottom:
//
// 1. the heading with the time of the newest read (`Heading`, `ReadAt`), the chart of the open pull requests over time
//    with its range switch (`OpenPullHistory`) and the page's one filter "Responsible person" (`PersonBar`, the address
//    key `person`), which drives every part below as well;
// 2. the pull requests of the chosen workgroup (the address key `wg`, the default workgroup without it; the
//    workgroups the user reads as the tabs `Levels`, "Link a pull request" for a writer): the five figures of the hub
//    (`counts`: open, with a conflict, not told or not read, auto-merge waiting, older than 24 hours with "should be
//    0"), each a button that sets its filter on the list below and leads there;
// 3. the open pull requests older than 24 hours by responsible person (`StalePeopleSection`), every person, each name
//    choosing that person for the page;
// 4. GitHub's open pull requests per repository of the organization's setting (`#repos`): the hub's two figures and
//    every row of the setting with the link to the repository's page, then one sentence why its count and the
//    workgroup's "Open" may differ;
// 5. the whole list of the workgroup's open pull requests (`#list`, `FullListSection`): search, filters, order and
//    every row with its actions (`PullRow`), "Load more" and "Load all";
// 6. the merged pull requests with reviews or fixes pending (`#obligations`), "Who worked on a pull request?"
//    (`InvolvedLookup`) and the production release (`ReleaseCard`).
//
// The workgroup's parts read the hub's open list and list of obligations of the workgroup, of the chosen person only
// (the query `person`, contracts/changes/PULLS-ONE-PAGE.md), each a list of its own in the store; the client counts
// nothing (CONTRIBUTING "The frontend shows what the database holds"). The page is the page that shows everything
// (`Page` with `fullList`, the owner's order in place of the calm overview of ADR-1516 section 4); its long lists stay
// windowed with "Load more". An address with a section in its fragment (`#list`, `#people`, `#obligations`, `#repos`,
// where the former pages lead, `onePage.ts`) shows that section once the page stands, and so does every new address the
// person opens; a filter written into the address scrolls nothing.
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigationType, useParams } from 'react-router-dom';
import { SORT_KEY, withAddress } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { pullLabel } from '../../../core/pulls/address';
import { AGE_FILTERS, AUTO_FILTERS, byAge, matchesFilters, needRank, STATE_FILTERS } from '../../../core/pulls/order';
import type { OpenCount } from '../../../core/repos/openCounts';
import type { PullCounts, StalePerson } from '../../../core/pulls/state';
import { Card } from '../../calm/Card';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListSection, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { type Figure, Overview } from '../../calm/Overview';
import { Page } from '../../calm/Page';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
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
import { PULLS_MAX_ROWS } from '../pulls/PullsAllScreen';
import { FIGURE_RING, LinkControl } from '../pulls/PullsScreen';
import { StalePeopleSection } from '../pulls/StalePeople';
import { OpenPullHistory, PERSON_KEY } from './OpenPullHistory';
import {
  Empty,
  Heading,
  type OpenCountsRead,
  PersonBar,
  Read,
  ReadAt,
  useColumns,
  useOpenCounts,
  usePersonChoice,
} from './OpenPullsScreen';
import { onePageAddress, type Section, sectionOf, WG_KEY } from './onePage';

const H2 = 'min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]';
const H3 = 'min-w-0 text-base font-semibold text-gray-900';
const SECTION = 'flex min-w-0 scroll-mt-4 flex-col gap-4';
const FIGURE_BUTTON =
  'text-left after:absolute after:inset-0 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** The filters of the list a figure sets (the keys of the address), and what each figure sets: "Open" clears them. */
const TILE_KEYS = ['state', 'auto', 'age'] as const;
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

/** The scope of a workgroup with the addresses of the one page: a workgroup's tab keeps the chosen person, a sub-page
 *  of before is the section of the page. */
function onePageScope(scope: PullsScope, choice: string): PullsScope {
  const search = choice === '' ? '' : `?${new URLSearchParams({ [PERSON_KEY]: choice }).toString()}`;
  return {
    ...scope,
    path: (id, page = false) => {
      const section: Section | null = page === false ? null : page === true || page === 'all' ? 'list' : page;
      return onePageAddress(scope.org, id, search, '', section);
    },
  };
}

export function OnePullsPage() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const [wg] = useQueryParam(WG_KEY);
  const { choice, person } = usePersonChoice();
  const counts = useOpenCounts(org, person);
  const found = usePullsScope(wg);
  useSectionScroll(found.kind === 'ready');
  // read at the page, so a workgroup that becomes known does not read the counts again
  const repos = <ReposSection org={org} read={counts} />;
  return (
    <Page testId="open-pulls" fullList data={{ 'data-one-page': 'true' }}>
      <header className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <Heading org={org} />
        <ReadAt at={counts.readAt} />
      </header>
      <OpenPullHistory org={org} />
      <PersonBar org={org} hint={t('pulls.one.person.hint')} />
      {found.kind === 'ready' ? (
        <Workgroup key={found.scope.wg} scope={onePageScope(found.scope, choice)} person={person} repos={repos} />
      ) : (
        <>
          <p
            className="text-sm text-gray-600"
            data-testid={`pulls.${found.kind === 'loading' ? 'screen.loading' : 'not-found'}`}
          >
            {t(found.kind === 'loading' ? 'pulls.screen.loading' : 'pulls.not-found')}
          </p>
          {repos}
        </>
      )}
    </Page>
  );
}

/** GitHub's open pull requests per repository of the organization's setting (module comment, part 4): the hub's two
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

/** The parts of the chosen workgroup (module comment, parts 2, 3, 5 and 6), with the repositories (`repos`) between
 *  the persons and the list. */
function Workgroup({
  scope,
  person,
  repos,
}: {
  readonly scope: PullsScope;
  readonly person: string | null;
  readonly repos: ReactNode;
}) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens
  const links = useLinks(org, wg, null, !locked, false, person);
  const owed = useLinks(org, wg, null, !locked, true, person);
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
        <header className="flex min-w-0 flex-wrap items-center gap-4">
          <div className="mr-auto flex min-w-0 items-center gap-x-1">
            <h2 id="workgroup-title" className={H2} data-testid="pulls.one.title">
              {t('pulls.one.wg.title', { wg: name })}
            </h2>
            <Info topic={t('pulls.one.wg.title', { wg: name })} testId="pulls.info">
              {t('pulls.one.wg.info')}
            </Info>
          </div>
          {/* no link while the workgroup is being unlocked: a link is sealed with the key of its current epoch */}
          {writer && !locked && <LinkControl scope={scope} />}
        </header>
        <Levels scope={scope} />
        <Unlocking org={org} wg={wg}>
          <Tiles counts={links.list.counts} />
          <People org={org} links={links} />
        </Unlocking>
      </section>
      {repos}
      <p className="text-sm text-gray-700" data-testid="pulls.one.differ">
        {t('pulls.one.differ')}
      </p>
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
          <ReleaseCard wg={wg} />
        </>
      )}
    </>
  );
}

/** The five figures of the hub (module comment, part 2); a figure is a button that sets its filter of the list (and
 *  clears the others), pressed while the list shows exactly its filter, and leads to the list. */
function Tiles({ counts }: { readonly counts: PullCounts | undefined }) {
  const { t, locale } = useI18n();
  const { values, write } = useUrlFilters(TILE_KEYS);
  const figure = (id: keyof PullCounts): Figure => {
    const sets = TILES[id];
    const pressed = TILE_KEYS.every((key) => (values[key] ?? '') === (sets[key] ?? ''));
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
              write({ state: sets.state ?? null, auto: sets.auto ?? null, age: sets.age ?? null }, 'push');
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
  return (
    <Overview
      figures={[figure('open'), figure('conflict'), figure('untold'), figure('waiting'), figure('stale')]}
      testId="pulls.summary"
    />
  );
}

/** Every person with open pull requests older than 24 hours (module comment, part 3), as the hub sends them on the
 *  first page of the open list; each name chooses the person for the page. Without the hub's breakdown (the feature
 *  `pulls_stale_by_person` off) the section says so and names no number. */
function People({ org, links }: { readonly org: string; readonly links: Links }) {
  const { t } = useI18n();
  const location = useLocation();
  const { list } = links;
  const choose = useCallback(
    (person: string) => {
      const next = withAddress(location, { [PERSON_KEY]: person });
      return `${location.pathname}${next.search}${next.hash}`;
    },
    [location],
  );
  const people: readonly StalePerson[] | undefined = list.stalePeople;
  return (
    <section id="people" aria-labelledby="people-title" className={SECTION} data-testid="pulls.one.people">
      <h3 id="people-title" className={H3}>
        {t('pulls.stale.people.title')}
      </h3>
      {list.status === 'ready' && people === undefined && (
        <p className="text-sm text-gray-600" data-testid="pulls.people.unavailable">
          {t('pulls.people.unavailable')}
        </p>
      )}
      {people !== undefined && people.length === 0 && (
        <p className="text-sm text-gray-600" data-testid="pulls.people.empty">
          {t('pulls.people.empty')}
        </p>
      )}
      {people !== undefined && people.length > 0 && <StalePeopleSection org={org} people={people} choose={choose} />}
    </section>
  );
}

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

/** The whole list of the workgroup's open pull requests (module comment, part 5): while a filter, "Oldest first" or
 *  "Load all" is set, every page of the hub is read, so a figure above and its filtered list agree. */
function PullList({ scope, links }: { readonly scope: PullsScope; readonly links: Links }) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const { list, items, more } = links;
  const [age] = useQueryParam('age');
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
    (entry: LinkEntry, values: Readonly<Record<string, string>>): boolean => matchesFilters(entry.link, values),
    [],
  );
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: 'age',
        label: t('pulls.filter.age'),
        options: AGE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.age.${value}`) })),
      },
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
    [t],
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
  // a failure after rows were loaded (a failed "Load more" or new read) stands above them
  const failedAbove = list.status === 'error' && items.length > 0;
  return (
    <FullListSection<LinkEntry>
      id="list"
      title={t('pulls.all.title', { wg: scope.wgName(wg) })}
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
      maxRows={PULLS_MAX_ROWS}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      onLoadMore={more}
      testId="pulls.all"
    />
  );
}

/** The merged pull requests whose reviews or fixes are pending (module comment, part 6; ADR-1153), which the open list
 *  never holds: the hub's list `state=obligation` of the workgroup, with "Load more". The search of the list above is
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
  return (
    <FullListSection<LinkEntry>
      id="obligations"
      title={t('pulls.obligations.title', { wg: scope.wgName(wg) })}
      intro={
        <>
          <p className="text-sm text-gray-700" data-testid="pulls.obligations.explain">
            {t('pulls.obligations.intro')}
          </p>
          {list.status === 'error' && items.length > 0 && <LinkError links={links} />}
        </>
      }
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
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      onLoadMore={links.more}
      testId="pulls.obligations"
    />
  );
}
