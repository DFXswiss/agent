// The page "Pull Requests" of an organization (the owner's orders of 2026-12-21, 2026-12-26 and 2026-12-29, ADR-1516
// sections 9, 12 and 15; the feature `pulls_one_page`): `/o/:org/pulls` is an overview. It says how many pull requests
// are open, how old they are, what holds them and who acts next, and every figure is the link to the list it counts.
// It shows no single pull request: rows and what a person does with one stand on the list pages (`EveryOpenScreen`,
// `../pulls/PullsHubLists.tsx`). Top to bottom:
//
// 1. the heading with the (i) that says what "open" means, and the time the hub counted the figures;
// 2. the two filters of the page, "Responsible person" (`person`) and "Age" (`age`, ADR-1516 section 11). An address that
//    names neither means "Mine" and "> 24h" (`filters.ts`);
// 3. directly below them the chart of the open pull requests over time (`OpenPullHistory`);
// 4. with a person chosen the workgroups (`Levels`): the hub counts a person within one workgroup, so the tabs stand
//    above everything they change. A workgroup of the address that the organization's log does not confirm reaches no
//    read: with a person the page then says that it was not found, without the chart and the figures of 5 and 6;
// 5. how many are open, in all and older than each age (`Ages`), the chosen age marked: the same four figures with
//    every age, so the page compares them;
// 6. for the chosen age, which each card names: what holds them (`states`), who acts next (`next`), and their kind with
//    those without a responsible task (`CountCard`); below them the counted repositories (those of the setting, the core
//    ones and every other of a GitHub owner with an active webhook), which follow no age, and how many the hub cannot
//    read or has not read completely yet (`Unreadable`);
// 7. the pull requests linked to tasks of the chosen workgroup (`Linked`): a different set, the only one with auto-merge,
//    notices and obligations, and the ones whose state the hub does not know, with the reasons; its figures are read
//    again whenever the hub stored a change of them (`useLinkQuery`);
// 8. "Who worked on a pull request?" (`InvolvedLookup`), closed until asked for: it starts from an address and belongs to
//    no list.
//
// Every figure is one stored value of the hub (`open-counts`, `core/repos/openCounts.ts`, and `counts` of the workgroup's
// links), equal to the total of the list it leads to with the same person, workgroup and age. The page adds, compares
// and derives none (CONTRIBUTING "The frontend shows what the database holds"); a figure the hub does not hold is
// "–", which leads to its list as well. An address of the former page that names a list's filter, order or search leads to that list (`useFormerList`),
// and one with a section in its fragment shows the part that took its place.
import { type ReactNode, useEffect, useRef } from 'react';
import { Link, Navigate, useLocation, useNavigationType, useParams } from 'react-router-dom';
import { type AddressChanges, addressWith, SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { AGE_CHOICES, AGE_KEY, type AgeChoice } from '../../../core/pulls/age';
import { ALL, PERSON_KEY } from '../../../core/pulls/filters';
import { LINK_SORTS, linkSort } from '../../../core/pulls/queries';
import { NEXT, NO_TASK, STATES } from '../../../core/repos/openAll';
import { loadOpenCounts, type OpenCounts } from '../../../core/repos/openCounts';
import { UNKNOWN_REASONS } from '../../../core/store/slices/pulls';
import type { TasksContext } from '../../../core/tasks/pull';
import { pullsAgeFilterActive } from '../../../core/work/features';
import { Card } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { type Figure, Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState } from '../../calm/ReadState';
import { RingMark, TONE_RING } from '../../calm/ring';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { InvolvedLookup } from '../../pulls/Involved';
import { LinkError } from '../../pulls/LinkList';
import { useLinkQuery } from '../../pulls/useLinkQuery';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { BUTTON } from '../members/ActionDialog';
import { Levels, type PullsScope, useLocked, usePullsScope } from '../pulls/parts';
import { HELD_KEY, REASON_KEY, UNKNOWN } from '../pulls/PullsHubLists';
import { AgeFilter } from './age';
import { EVERY_FILTER_KEYS, EVERY_KEYS, everyOpenPath, KIND_KEY, STATE_TONE } from './EveryOpenPull';
import { PageDefaults, useAgeChoice, useNamedChoices, usePersonChoice, useWgChoice } from './filters';
import { type FormerList, formerState } from './FormerLists';
import { LINK_FILTER_KEYS } from './LinkedPulls';
import { onePageAddress, type Section, sectionOf, WG_KEY } from './onePage';
import { OpenPullHistory } from './OpenPullHistory';
import { allReposPath, Empty, type OrgRead, PersonBar, Unreadable, useOrgRead, withPerson } from './OpenPullsScreen';

/** The keys of the two filters of the whole page. */
const PAGE_FILTERS = [PERSON_KEY, AGE_KEY];
/** The keys that lead an address to the list of every open pull request: its filters and its order on the former page,
 *  whose own age (`oage`) counted only while the page had no age filter, as on the list page, and "Who acts next"
 *  (`onext`), which only the list page has. */
const FORMER_EVERY = [...EVERY_FILTER_KEYS, EVERY_KEYS.next, EVERY_KEYS.sort];
/** The figures "open" by age in the order of the page: every age first. */
const AGES: readonly (AgeChoice | null)[] = [null, ...AGE_CHOICES];

const H2 = 'min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]';
const SECTION = 'flex min-w-0 scroll-mt-4 flex-col gap-4';
/** The link of a tile or a row that fills it. */
const FILL =
  'after:absolute after:inset-0 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
/** A link in a line of its own. */
const TEXT_LINK = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline md:min-h-6';
/** What stands for a figure the hub does not hold. It is a link as every figure is: the list exists without the number,
 *  and says there what is missing (repositories without a current read, a failed read). */
const NO_FIGURE = '–';

/** The tone of the ring of each age: the older, the more it needs a person. */
const AGE_TONE: Readonly<Record<AgeChoice, Tone>> = { '24h': 'warn', '3d': 'bad', '7d': 'bad' };

/** The part of the page that shows what a former section showed. */
const PART_OF: Readonly<Partial<Record<Section, Section>>> = { people: 'list', obligations: 'list' };

/** Shows the part named in the fragment once the page stands, and again for every address opened later (a link, the way
 *  back); an address written in place (a filter) scrolls nothing. */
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
    if (section !== null) document.getElementById(PART_OF[section] ?? section)?.scrollIntoView?.({ block: 'start' });
  }, [ready, key, hash, type]);
}

/** The page with its defaults: "Mine" and "> 24h" while the address names no person and no age (`filters.ts`). */
export function OnePullsPage() {
  return (
    <PageDefaults.Provider value>
      <Complete />
    </PageDefaults.Provider>
  );
}

/** The search an address of the former page means, '' for none: in the fragment of another section than the linked list
 *  or the merged ones the former page searched nothing. */
function useFormerSearch(): string {
  const [text] = useQueryParam(SEARCH_KEY);
  const section = sectionOf(useLocation().hash);
  return section === null || section === 'list' || section === 'obligations' ? text : '';
}

/** The list an address of the former page means, null for the overview: a search belongs to the linked list, or to the
 *  merged ones where the address leads to them; a filter or an order other than the first to the list that has it. The
 *  former page showed both lists: where the address names choices of both, its section decides, else a filter of the
 *  linked list goes before the other list, and that one before the linked list's order alone. `others` are the lists it
 *  names choices of as well, which the opened one offers (`FormerLists`). */
function useFormerList(
  org: string,
  wg: string,
): { readonly meant: 'all' | 'obligations' | 'open' | null; readonly others: readonly FormerList[] } {
  const searched = useFormerSearch() !== '';
  const section = sectionOf(useLocation().hash);
  const { values: linked } = useUrlFilters(LINK_FILTER_KEYS);
  const { values: every } = useUrlFilters(FORMER_EVERY);
  const [sort] = useQueryParam(SORT_KEY);
  const everyOpen = useFormerOpen(org, wg);
  const named = useNamedChoices();
  const filtered = LINK_FILTER_KEYS.some((key) => linked[key] !== '');
  const ordered = linkSort(sort) !== LINK_SORTS[0];
  const open = FORMER_EVERY.some((key) => every[key] !== '');
  const meant = (() => {
    if (searched) return section === 'obligations' ? section : 'all';
    if (open && section === 'open') return 'open';
    if (filtered || (ordered && (!open || section === 'list'))) return 'all';
    return open ? 'open' : null;
  })();
  // without a workgroup in the address its default one: `/o/:org/pulls/all` leads there with the choices
  const place = `/o/${encodeURIComponent(org)}${wg === '' ? '' : `/w/${encodeURIComponent(wg)}`}/pulls/all`;
  const choices = { ...linked, [SORT_KEY]: sort, [PERSON_KEY]: named.person, [AGE_KEY]: named.age };
  const others: readonly FormerList[] = [
    ...(open && meant !== 'open' ? [{ list: 'open' as const, to: everyOpen }] : []),
    ...((filtered || ordered) && meant !== 'all' ? [{ list: 'all' as const, to: addressWith(place, choices) }] : []),
  ];
  return { meant, others };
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
  const found = usePullsScope(wg);
  const { meant, others } = useFormerList(org, wg);
  // a workgroup that is not found counts nobody's pull requests; without a person the figures do not depend on it
  const counted = choice === '' || found.kind !== 'not-found';
  // a workgroup that is not found has no list to lead to: the page stands and says so; the list of every open pull
  // request depends on it only with a person
  const former = found.kind === 'not-found' && (meant !== 'open' || !counted) ? null : meant;
  // the hub refuses a workgroup it does not know: none goes out with a person before the organization's log confirms it
  const confirmed = choice === '' || wg === '' || found.kind === 'ready';
  const read = useAges(org, person, aged, ready && counted && confirmed && former === null);
  useSectionScroll(found.kind === 'ready');
  if (former === 'open' && confirmed) return <FormerOpen org={org} wg={wg} others={others} />;
  if (former !== null && former !== 'open' && found.kind === 'ready') {
    return <FormerLinked scope={found.scope} page={former} others={others} />;
  }
  const chosen = read.answer?.[aged ? AGES.indexOf(age) : 0] ?? null;
  // the workgroups lead to this page of another one with the chosen person and age
  const search = withPerson('', named.person, named.age);
  const scope =
    found.kind === 'ready' ? { ...found.scope, path: (id: string) => onePageAddress(org, id, search, '', null) } : null;
  return (
    <Page
      testId="open-pulls"
      data={{ 'data-one-page': 'true' }}
      head={
        <PageHead
          title={<span data-testid="open-pulls.title">{t('pulls.heading')}</span>}
          info={
            <Info topic={t('pulls.heading')} testId="open-pulls.info">
              {t('pulls.one.info')}
              {t('pulls.one.info.person')}
            </Info>
          }
          tools={<Counted at={chosen?.countedAt ?? null} />}
          testId="open-pulls.head"
        />
      }
    >
      {/* the filters of the whole page and the chart they filter directly below them: nothing may stand between the two,
          so what they filter is said behind the (i) of their row */}
      <PersonBar
        org={org}
        hint={t(aged ? 'pulls.one.filters.hint' : 'pulls.one.person.hint')}
        {...(aged && { aside: <AgeFilter /> })}
      />
      {counted && <OpenPullHistory org={org} ready={confirmed} />}
      {/* only while every repository is counted: beside an uncounted one a zero says nothing about the rest */}
      {(choice !== '' || ageChoice !== '') && chosen?.total === 0 && chosen.uncounted === 0 && (
        <NothingMatches aged={aged} />
      )}
      {choice !== '' && scope !== null && <Levels scope={scope} />}
      {counted && (
        <Figures org={org} read={read} chosen={chosen} age={age} aged={aged} wg={wg} everyone={choice === ''} />
      )}
      {scope !== null ? (
        <Linked
          key={scope.wg}
          scope={scope}
          person={person}
          age={age}
          ready={ready}
          everyone={choice === ''}
          {...(choice === '' && { tabs: <Levels scope={scope} /> })}
        />
      ) : (
        <p
          className="text-sm text-gray-600"
          data-testid={`pulls.${found.kind === 'loading' ? 'screen.loading' : 'not-found'}`}
        >
          {t(found.kind === 'loading' ? 'pulls.screen.loading' : 'pulls.not-found')}
        </p>
      )}
    </Page>
  );
}

/** The list of every open pull request with the choices of an address of the former page, which names its order by a key
 *  of its own (`EVERY_KEYS.sort`): the filters, the order, the person, the age and the workgroup. */
function useFormerOpen(org: string, wg: string): string {
  const { values } = useUrlFilters(FORMER_EVERY);
  const named = useNamedChoices();
  const { [EVERY_KEYS.sort]: sort, ...filters } = values;
  const kept = { [PERSON_KEY]: named.person, [AGE_KEY]: named.age, [WG_KEY]: wg, ...filters, [SORT_KEY]: sort! };
  return addressWith(everyOpenPath(org), kept);
}

/** The way on of an address with a filter of the former list of every open pull request. */
function FormerOpen({
  org,
  wg,
  others,
}: {
  readonly org: string;
  readonly wg: string;
  readonly others: readonly FormerList[];
}) {
  return <Navigate to={useFormerOpen(org, wg)} state={formerState(others)} replace />;
}

/** The way on of an address with a search, a filter or an order of the former lists of the workgroup's links: the list
 *  page with the person and the age, the open one with its filters and order as well. */
function FormerLinked({
  scope,
  page,
  others,
}: {
  readonly scope: PullsScope;
  readonly page: 'all' | 'obligations';
  readonly others: readonly FormerList[];
}) {
  const { values } = useUrlFilters(LINK_FILTER_KEYS);
  const [sort] = useQueryParam(SORT_KEY);
  const text = useFormerSearch();
  const named = useNamedChoices();
  const kept = {
    ...(page === 'all' && { ...values, [SORT_KEY]: sort }),
    [PERSON_KEY]: named.person,
    [AGE_KEY]: named.age,
    [SEARCH_KEY]: text,
  };
  return <Navigate to={addressWith(scope.list(scope.wg, page), kept)} state={formerState(others)} replace />;
}

/** The hub's stored figures of the person (in the workgroup of the address) or of everyone, one answer for each of
 *  `AGES`, or for every age alone while the page has no age filter. The chosen age changes nothing here, so a choice
 *  reads nothing. */
function useAges(org: string, person: string | null, aged: boolean, ready: boolean): OrgRead<readonly OpenCounts[]> {
  const wg = useWgChoice();
  const ages = aged ? AGES : AGES.slice(0, 1);
  // one repository of each answer is read, and none shown: the figures and the number of all count
  const load = (tasks: TasksContext) => Promise.all(ages.map((age) => loadOpenCounts(tasks, org, person, age, 1, wg)));
  const place = person === null ? '' : `${person} ${wg ?? ''}`;
  return useOrgRead<readonly OpenCounts[]>(org, `figures ${place} ${String(aged)}`, ready ? load : null);
}

/** When the hub counted the figures of the page; nothing before its first count. */
function Counted({ at }: { readonly at: string | null }) {
  const { t } = useI18n();
  if (at === null) return null;
  return (
    <p className="flex items-center gap-x-1 text-xs text-gray-600" data-testid="pulls.one.counted" data-at={at}>
      {t('pulls.one.counted')} <TimeLabel at={Date.parse(at)} variant="log" testId="pulls.one.counted.at" />
    </p>
  );
}

/** Moves the focus to the filter "Responsible person", which now holds the choice, because the control that had the focus
 *  is gone. The filter is a select, or a searched field when there are more than ten choices (`PickerSelect`). */
const focusPersonFilter = (): void =>
  document
    .querySelector<HTMLElement>(`[data-testid="open-pulls.person"] :is(select, input)[data-key="${PERSON_KEY}"]`)
    ?.focus();

/** One sentence and "Show all" while the hub's figure of the chosen filters is zero. "Show all" names both filters as
 *  `all` in one entry of the history. */
function NothingMatches({ aged }: { readonly aged: boolean }) {
  const { t } = useI18n();
  const { write } = useUrlFilters(PAGE_FILTERS);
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

/** One figure of a card: its name, the list it leads to and the hub's number, undefined while the hub holds none. */
interface CountEntry {
  readonly id: string;
  readonly label: string;
  readonly to: string;
  readonly count: number | undefined;
  readonly tone?: Tone;
}

function CountRow({ item }: RowProps<CountEntry>) {
  const { locale } = useI18n();
  return (
    <Link
      to={item.to}
      className={`flex min-h-7 min-w-0 items-center gap-x-2 text-sm text-gray-900 ${FILL}`}
      data-testid="pulls.count"
      data-id={item.id}
      {...(item.count !== undefined && { 'data-count': item.count })}
    >
      {item.tone !== undefined && <RingMark kind={TONE_RING[item.tone]} />}
      <span className="mr-auto min-w-0 [overflow-wrap:anywhere]">{item.label}</span>
      <span className="shrink-0 font-semibold tabular-nums">
        {item.count === undefined ? NO_FIGURE : formatNumber(item.count, locale)}
      </span>
    </Link>
  );
}

/** A card of figures of the chosen age, which stands beside its title. */
function CountCard({
  id,
  title,
  age,
  items,
  info,
}: {
  readonly id: string;
  readonly title: string;
  readonly age: AgeChoice | null;
  readonly items: readonly CountEntry[];
  readonly info: string;
}) {
  const { t } = useI18n();
  const testId = `pulls.one.${id}`;
  return (
    <Card
      title={title}
      titleId={`${id}-title`}
      info={
        <Info topic={title} testId={`${testId}.info`}>
          {info}
        </Info>
      }
      {...(age !== null && {
        tools: (
          <span className="text-xs text-gray-600" data-testid={`${testId}.age`} data-age={age}>
            {t(`pulls.one.age.${age}`)}
          </span>
        ),
      })}
      testId={testId}
    >
      <OverviewList<CountEntry>
        label={title}
        items={items}
        getKey={(item) => item.id}
        Row={CountRow}
        rowAttributes={() => ({ className: 'relative' })}
        framed={false}
        testId={`${testId}.rows`}
      />
    </Card>
  );
}

/** The figures of the open pull requests of the counted repositories (module comment, parts 5 and 6). */
function Figures({
  org,
  read,
  chosen,
  age,
  aged,
  wg,
  everyone,
}: {
  readonly org: string;
  readonly read: OrgRead<readonly OpenCounts[]>;
  /** The answer of the chosen age, null while there is none. */
  readonly chosen: OpenCounts | null;
  readonly age: AgeChoice | null;
  readonly aged: boolean;
  /** The workgroup the address names, '' for the default one. */
  readonly wg: string;
  readonly everyone: boolean;
}) {
  const { t, locale } = useI18n();
  const named = useNamedChoices();
  const repos = chosen?.reposTotal;
  const choices = { [PERSON_KEY]: named.person, [AGE_KEY]: named.age, [WG_KEY]: wg };
  /** The list of every open pull request with the choices of the page and `changes`. */
  const list = (changes: AddressChanges) => addressWith(everyOpenPath(org), { ...choices, ...changes });
  if (repos === 0) {
    return (
      <div className="flex min-w-0 flex-col gap-2">
        <Empty />
        {/* no figure stands for them here, but the entry of the production release stands on their list */}
        <Link className={TEXT_LINK} to={list({ [KIND_KEY]: 'release' })} data-testid="pulls.one.release">
          {t('pulls.every.release.title')}
        </Link>
      </div>
    );
  }
  const figures = chosen?.figures ?? null;
  const tile = (of: AgeChoice | null, index: number): Figure => {
    const total = read.answer?.[index]?.total ?? undefined;
    const label = t(`pulls.one.age.${of ?? 'all'}`);
    const shown = total === undefined ? NO_FIGURE : formatNumber(total, locale);
    return {
      id: of ?? 'all',
      label,
      ring: of === null ? 'busy' : AGE_TONE[of],
      value: (
        <Link
          className={FILL}
          to={list({ [AGE_KEY]: aged ? (of ?? ALL) : '' })}
          aria-label={`${label}: ${shown}`}
          {...(aged && of === age && { 'aria-current': 'true' as const })}
          data-testid={`pulls.one.age.${of ?? 'all'}`}
          data-count={total}
        >
          {shown}
        </Link>
      ),
    };
  };
  return (
    <section
      id="open"
      aria-label={t('pulls.every.all.title')}
      className={SECTION}
      aria-busy={read.answer === null && read.error === null}
      data-testid="pulls.one.figures"
      data-counted={String(figures !== null)}
    >
      {read.error !== null && (
        <ReadState read={read} failed="repos.open.failed" loading="repos.open.loading" testId="open-pulls" />
      )}
      <Overview figures={(aged ? AGES : AGES.slice(0, 1)).map(tile)} testId="pulls.one.ages" />
      <div className="grid min-w-0 items-start gap-4 md:gap-6 lg:grid-cols-3">
        <CountCard
          id="holds"
          title={t('pulls.one.holds.title')}
          info={t('pulls.one.holds.info')}
          age={age}
          items={STATES.map((state) => ({
            id: state,
            label: t(`pulls.every.state.${state}`),
            to: list({ [EVERY_KEYS.state]: state }),
            count: figures?.all.states[state],
            tone: STATE_TONE[state],
          }))}
        />
        <CountCard
          id="next"
          title={t('pulls.every.filter.next')}
          info={t('pulls.one.next.info')}
          age={age}
          items={NEXT.map((next) => ({
            id: next,
            label: t(`pulls.every.filter.next.${next}`),
            to: list({ [EVERY_KEYS.next]: next }),
            count: figures?.all.next[next],
          }))}
        />
        <CountCard
          id="kinds"
          title={t('pulls.one.kinds.title')}
          info={t('pulls.one.kinds.info')}
          age={age}
          items={[
            {
              id: 'feature',
              label: t('pulls.every.feature.title'),
              to: list({ [KIND_KEY]: 'feature' }),
              count: figures?.feature.open,
            },
            {
              id: 'release',
              label: t('pulls.every.release.title'),
              to: list({ [KIND_KEY]: 'release' }),
              count: figures?.release.open,
            },
            // a person is the responsible one of a task, so none of theirs is without one
            ...(everyone
              ? [
                  {
                    id: 'no-task',
                    label: t('pulls.one.kinds.no-task'),
                    to: list({ [EVERY_KEYS.task]: NO_TASK }),
                    count: figures?.all.noTask,
                  },
                ]
              : []),
          ]}
        />
      </div>
      {/* the counted repositories are the same whatever age is chosen, so their number stands in no card of the age */}
      <div id="repos" className="flex min-w-0 scroll-mt-4 flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <Link
          className="inline-flex min-h-11 items-center text-blue-800 underline md:min-h-6"
          to={addressWith(allReposPath(org), choices)}
          data-testid="pulls.one.repos"
          data-count={repos}
        >
          {t('pulls.one.repos', { count: repos === undefined ? NO_FIGURE : formatNumber(repos, locale) })}
        </Link>
        {/* no link: the hub has no list of exactly these repositories, and the client filters none */}
        {chosen !== null && chosen.uncounted > 0 && (
          <p className="min-w-0 text-yellow-800" data-testid="pulls.one.uncounted" data-count={chosen.uncounted}>
            {t('pulls.one.uncounted', { count: formatNumber(chosen.uncounted, locale) })}
          </p>
        )}
        {chosen !== null && <Unreadable counts={chosen} to={addressWith(allReposPath(org), choices)} />}
      </div>
    </section>
  );
}

/** The pull requests linked to tasks of the workgroup and the lookup (module comment, parts 7 and 8). */
function Linked({
  scope,
  person,
  age,
  ready,
  everyone,
  tabs,
}: {
  readonly scope: PullsScope;
  readonly person: string | null;
  readonly age: AgeChoice | null;
  /** False while the chosen person is not known yet: nothing is read. */
  readonly ready: boolean;
  readonly everyone: boolean;
  /** The workgroups, where the page does not name them above. */
  readonly tabs?: ReactNode;
}) {
  const { t, locale } = useI18n();
  const named = useNamedChoices();
  const { org, wg } = scope;
  const locked = useLocked(org, wg);
  // only the hub's figures are wanted: one row of the open list, which the page does not show, and one of the persons
  const links = useLinkQuery(org, wg, locked || !ready ? null : { person, age, limit: 1, people: 1 }, false);
  const { counts, openPeopleTotal } = links.list;
  const title = t('pulls.every.linked.title', { wg: scope.wgName(wg) });
  const choices = { [PERSON_KEY]: named.person, [AGE_KEY]: named.age };
  const open = (changes: AddressChanges = {}) => addressWith(scope.list(wg, 'all'), { ...choices, ...changes });
  const figure = (id: string, label: string, to: string, count: number | undefined, ring?: Tone): Figure => {
    const shown = count === undefined ? NO_FIGURE : formatNumber(count, locale);
    return {
      id,
      label,
      ...(ring !== undefined && { ring }),
      value: (
        <Link
          className={FILL}
          to={to}
          aria-label={`${label}: ${shown}`}
          data-testid={`pulls.summary.link.${id}`}
          data-count={count}
        >
          {shown}
        </Link>
      ),
    };
  };
  // the reasons of the unknown ones the hub names a number for, each its part of the list
  const reasons = UNKNOWN_REASONS.filter((reason) => (counts?.unknownReasons?.[reason] ?? 0) > 0);
  return (
    <section id="list" aria-labelledby="linked-title" className={SECTION} data-testid="pulls.screen" data-wg={wg}>
      <div className="flex min-w-0 items-center gap-x-1">
        <h2 id="linked-title" className={H2} data-testid="pulls.one.title">
          {title}
        </h2>
        <Info topic={title} testId="pulls.info">
          {t('pulls.one.linked.info')}
          {t('pulls.unknown.intro')}
        </Info>
      </div>
      {tabs}
      <Unlocking org={org} wg={wg}>
        <LinkError links={links} />
        <Overview
          figures={[
            figure('open', t('pulls.one.summary.open'), open(), counts?.open, 'busy'),
            figure('waiting', t('pulls.summary.waiting'), open({ auto: 'waiting' }), counts?.waiting, 'warn'),
            figure('untold', t('pulls.summary.untold'), open({ state: 'untold' }), counts?.untold, 'warn'),
            figure(
              'obligation',
              t('pulls.obligations.link'),
              addressWith(scope.list(wg, 'obligations'), choices),
              counts?.obligation,
              'warn',
            ),
            figure('unknown', t('pulls.state.unknown'), open({ [HELD_KEY]: UNKNOWN }), counts?.unknown, 'neutral'),
            // a hub that names no numbers per person has no list of them either
            ...(everyone && (counts === undefined || openPeopleTotal !== undefined)
              ? [
                  figure(
                    'people',
                    t('pulls.one.linked.people'),
                    addressWith(scope.list(wg, 'people'), { [AGE_KEY]: named.age }),
                    openPeopleTotal,
                  ),
                ]
              : []),
          ]}
          testId="pulls.summary"
        />
        {reasons.length > 0 && (
          <Card title={t('pulls.one.linked.why')} testId="pulls.one.why">
            <OverviewList<CountEntry>
              label={t('pulls.one.linked.why')}
              items={reasons.map((reason) => ({
                id: reason,
                label: t(`pulls.unknown.reason.${reason}`),
                to: open({ [HELD_KEY]: UNKNOWN, [REASON_KEY]: reason }),
                count: counts?.unknownReasons?.[reason],
              }))}
              getKey={(item) => item.id}
              Row={CountRow}
              rowAttributes={() => ({ className: 'relative' })}
              framed={false}
              testId="pulls.one.why.rows"
            />
          </Card>
        )}
        <Disclosure summary={t('pulls.involved.lookup')} urlKey="lookup" testId="pulls.lookup">
          <InvolvedLookup org={org} wg={wg} />
        </Disclosure>
      </Unlocking>
    </section>
  );
}
