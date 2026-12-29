// The full list of the open pull requests of a workgroup (calm pages WP-6, ADR-796 C4): `/o/:org/w/:wg/pulls/all` (the
// default workgroup's former `/o/:org/pulls/all` leads here, ADR-1516 section 6), the sub-page "Show all {n}" of the
// landing page leads to. In the shared sub-page shell (`FullListPage`): the way back, the heading with the workgroup's
// name, the level bar of the workgroups the user reads (the same list of another workgroup), a search over the pull
// requests (`owner/name#n`), the filters "Age" (older than 24 hours, the hub's `stale`, PR-AGE-RESPONSIBLE),
// "Responsible" (mine, nobody, or one person: the person of the link, else of its task, `core/pulls/person.ts`; no
// "nobody" while the hub has the feature `pulls_stale_by_person` on, which names a person for every row), "State" (a
// merge state the platform keeps, past the bound of ADR-608, or none kept yet) and "Auto-merge" (the hub's states of
// ADR-695), the order ("Needs action first", the default and the order of the landing page, "Newest first", the hub's
// order, or "Oldest first"), and every loaded row (`PullRow`) in the shared windowed list – only the rendered rows read
// their state through a device –, read on while the hub has further pages. Search, filters and order stand in
// the address, the search text in the fragment (D-796-4), so a filtered list is a link that can be kept and sent.
//
// While a filter or "Oldest first" is set, the page reads every page of the open list (only the open pull requests of
// the workgroup, a few hundred at most), so a figure of the landing page and the filtered list it leads to agree and
// the oldest pull requests, which stand on the last pages, are among the rows. While "Responsible" is set, the task
// rows and openers of every loaded link are read (`readPeople`), so the filter takes every loaded row, not only the
// rendered ones; a row whose person is not read yet passes no person.
import { useEffect, useMemo } from 'react';
import { pullLabel } from '../../../core/pulls/address';
import { AGE_FILTERS, AUTO_FILTERS, byAge, matchesFilters, needRank, STATE_FILTERS } from '../../../core/pulls/order';
import { INVOLVED_LIST, LIST_KEY } from '../../../core/pulls/deeplink';
import { matchesPerson, readPeople, selectLinkPeople } from '../../../core/pulls/person';
import { featureOn, PULLS_STALE_BY_PERSON, pullsOnePageOn } from '../../../core/work/features';
import { idOf } from '../../../core/pulls/state';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import type { FilterDef } from '../../calm/FilterBar';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { InvolvedOfLink } from '../../pulls/InvolvedAll';
import { type LinkEntry, LinkError, linkKey, LinkRow, LinkState, PULLS_MAX_ROWS, useLinks } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { sameValue } from '../members/lists';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { usePeople } from '../tasks/tickets';
import { Levels, type PullsScope, ScopeGate, useLocked } from './parts';
import { HubAll } from './PullsHubLists';

/** The list as the hub orders, filters and counts it while the feature `pulls_one_page` is on (`HubAll`, ADR-1516
 *  section 12), else the page of before; with `?list=involved` every task that worked on the link `epoch` and `tag`
 *  name, which has no page of a pull request (`InvolvedOfLink`). */
export function PullsAllScreen() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [list] = useQueryParam(LIST_KEY);
  const List = useStore(pullsOnePageOn, app.store) ? HubAll : All;
  return (
    <ScopeGate>
      {(scope) =>
        list === INVOLVED_LIST ? (
          <InvolvedOfLink
            key={scope.wg}
            org={scope.org}
            wg={scope.wg}
            back={{ to: scope.path(scope.wg), label: t('pulls.all.back') }}
          />
        ) : (
          <List key={scope.wg} scope={scope} />
        )
      }
    </ScopeGate>
  );
}

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

function All({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens (Review 2, defect 1)
  const links = useLinks(org, wg, null, !locked);
  const { list, items } = links;
  const me = useStore((state) => state.me.userId, app.store);
  // while the hub names the person of every row (PR-STALE-BY-PERSON) no link is without one: "nobody" is no choice
  const everyHasPerson = useStore((state) => featureOn(state.config.config, PULLS_STALE_BY_PERSON), app.store);
  const people = usePeople(org);
  const { state: log } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const [personFilter, setPersonFilter] = useQueryParam('person');
  // an older address with "nobody" names no choice while the hub names every row's person: it is no filter then, so
  // the page shows every row and no chip without a choice instead of an empty list
  const noChoice = everyHasPerson && personFilter === 'nobody';
  useEffect(() => {
    if (noChoice) setPersonFilter(null, 'effect');
  }, [noChoice, setPersonFilter]);
  const [age] = useQueryParam('age');
  const [stateFilter] = useQueryParam('state');
  const [auto] = useQueryParam('auto');
  const [sort] = useQueryParam('sort');
  const selectPeople = useMemo(() => selectLinkPeople(items), [items]);
  const persons = useStore(selectPeople, app.store);
  useEffect(() => {
    if (personFilter !== '') void readPeople(app.tasks, items);
  }, [app, items, personFilter]);
  // a filter or "Oldest first" takes every open pull request, not the newest loaded ones: the old ones stand on the
  // last pages of the hub's order (Review 1, defect 1), so the list reads page after page while one is set
  const whole = [personFilter, age, stateFilter, auto].some((value) => value !== '') || sort === 'oldest';
  const { more } = links;
  useEffect(() => {
    if (whole && list.status === 'ready' && list.nextCursor !== null) more();
  }, [whole, list.status, list.nextCursor, more]);
  // a failure after rows were loaded (a failed further page or new read) stands above them (Review 2, defect 2)
  const failedAbove = !locked && list.status === 'error' && items.length > 0;
  const intro =
    scope.workgroups.length > 1 || failedAbove ? (
      <>
        <Levels scope={scope} all />
        {failedAbove && <LinkError links={links} />}
      </>
    ) : undefined;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const matches = useMemo(
    () =>
      (entry: LinkEntry, values: Readonly<Record<string, string>>): boolean =>
        matchesFilters(entry.link, values) &&
        // `persons` is read from the same items as the entries: every entry has its person
        matchesPerson(persons.get(idOf(entry.link))!, values.person, me),
    [persons, me],
  );
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: 'age',
        label: t('pulls.filter.age'),
        options: AGE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.age.${value}`) })),
      },
      {
        key: 'person',
        label: t('pulls.filter.person'),
        options: [
          { value: 'mine', label: t('pulls.filter.person.mine') },
          ...(everyHasPerson ? [] : [{ value: 'nobody', label: t('pulls.filter.person.nobody') }]),
          ...people.map((person) => ({ value: person.id, label: person.name })),
          // a person in the address who is no option (left the organization, or the log is not read yet) is named as
          // the rows name them, never shown as an ID (C9, Review 2)
          ...(['', 'mine', 'nobody'].includes(personFilter) || people.some((person) => person.id === personFilter)
            ? []
            : [{ value: personFilter, label: personName(t, directory, personFilter) }]),
        ],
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
    [t, people, personFilter, directory, everyHasPerson],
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
  return (
    <FullListPage<LinkEntry>
      title={t('pulls.all.title', { wg: scope.wgName(wg) })}
      back={{ to: scope.path(wg), label: t('pulls.all.back') }}
      {...(intro !== undefined && { intro })}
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
      // while the workgroup is being unlocked the page keeps its heading, way back and workgroup bar and shows that
      // line in place of the list (ADR-058 section 2)
      ready={!locked && (list.status === 'ready' || items.length > 0)}
      empty={locked ? <Unlocking org={org} wg={wg} /> : <LinkState links={links} empty={t('pulls.empty')} />}
      maxRows={PULLS_MAX_ROWS}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={links.more}
      testId="pulls.all"
    />
  );
}
