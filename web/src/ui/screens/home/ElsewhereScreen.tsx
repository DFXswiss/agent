// Every other organization whose tasks a number of the situations counts (the sub-page
// `/o/:org/situation/organizations`, right `org:member`; 06-web.md section 4.0, calm pages ADR-796 C4): the full list
// the link "In other organizations" (`ElsewhereLink`) leads to, of the situation the address names
// (`?show=`) or of the open tasks of the view by person (`?by=person`), in the sub-page shell with the way back to that
// view and the shared windowed list (`home.situation.organizations`), ten at a time from the hub while scrolling, with
// the hub's number of all of them (`useElsewhere.ts`). A search finds an organization by its name; the order is the
// hub's, the newest organization or the most tasks first, or by name. The names are sealed for the hub, so the search
// and the order by name read every further page first and apply only to the whole list. A row leads to the same view of
// its organization. Until the hub has counted (its number of them is null) the page waits and never says that there is
// none. A read that failed says so with its reason and "Reload", never "Loading".
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/mainagent';
import { useMemo } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { shownTile } from '../../../core/attention/tiles';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import { useOrgNames } from '../../subscriptions/orgNames';
import { BY_PERSON, type Elsewhere, elsewhereItem, elsewhereKey, ElsewhereRow } from './Elsewhere';
import { useElsewhere } from './useElsewhere';

/** The order of the address the hub answers by its stored numbers (`sort=tasks`). */
const MOST = 'count';

export function HomeElsewhereScreen() {
  const { org } = useParams() as { readonly org: string };
  const [search] = useSearchParams();
  const { t, locale } = useI18n();
  const show = search.get('by') === 'person' ? null : shownTile(search.get('show'));
  const of = useMemo(() => (show === null ? BY_PERSON : { show }), [show]);
  const [sort] = useQueryParam(SORT_KEY);
  const { rows, code, total, paging, reload } = useElsewhere(org, of, sort === MOST ? 'tasks' : 'newest');
  const items = useMemo(() => (rows ?? []).map((row) => elsewhereItem(row, of)), [rows, of]);
  const names = useOrgNames(useMemo(() => items.map((item) => item.org), [items]));
  const text = useMemo(() => {
    const known = new Map(names);
    // `useOrgNames` names every organization it is asked for, '' while the name is not known
    return (item: Elsewhere): string => known.get(item.org)!;
  }, [names]);
  const sorts = useMemo<readonly SortDef<Elsewhere>[]>(
    () => [
      { id: 'newest', label: t('attention.overview.elsewhere.sort.newest'), compare: asGiven },
      { id: MOST, label: t('attention.overview.elsewhere.sort.count'), compare: asGiven },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const query = useQueryParam(SEARCH_KEY)[0].trim();
  const searching = query !== '';
  // the hub orders by the number of the tasks: only the order by name needs the whole list
  useWholeList(
    sorts.filter(({ id }) => id !== MOST),
    paging,
    searching,
  );
  const waits = (searching && paging.hasMore) || (rows?.length === 0 && total === null);
  const state = {
    read: { answer: waits ? null : rows, error: code, reload },
    failed: 'attention.overview.elsewhere.failed',
    loading: 'attention.loading',
    testId: 'home.elsewhere',
  };
  return (
    <FullListPage<Elsewhere>
      title={t('attention.overview.elsewhere.title')}
      back={
        show === null
          ? { to: `/o/${encodeURIComponent(org)}/people`, label: t('mainagent.people.title') }
          : { to: `/o/${encodeURIComponent(org)}/situation?show=${show}`, label: t('home.situations') }
      }
      testId="home.elsewhere"
      intro={
        <>
          <p className="text-sm text-gray-700" data-testid="home.elsewhere.of" data-of={show ?? 'open'}>
            {t(`attention.overview.${show ?? 'open'}`)}
          </p>
          {/* the end of the list says it of a further page */}
          {items.length > 0 && !paging.failed && <StaleFailure {...state} />}
        </>
      }
      listId="home.situation.organizations"
      items={items}
      getKey={elsewhereKey}
      Row={ElsewhereRow}
      text={text}
      searchLabel={t('attention.overview.elsewhere.search')}
      searchPlaceholder={t('attention.overview.elsewhere.search')}
      sorts={sorts}
      byHub={{
        searched: true,
        narrowed: searching,
        asked: JSON.stringify([query, sort]),
        resting: false,
        total,
        exact: true,
      }}
      // nothing is said of a list that is not whole for a search, or that the hub has not counted
      ready={rows !== null && !waits}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      empty={
        rows === null || waits || code !== null ? (
          <ReadState {...state} />
        ) : (
          <p className="text-sm text-gray-600" data-testid="home.elsewhere.empty">
            {t('attention.overview.elsewhere.empty')}
          </p>
        )
      }
    />
  );
}
