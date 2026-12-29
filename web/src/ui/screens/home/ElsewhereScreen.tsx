// Every other organization whose tasks a number of the situations counts (the sub-page
// `/o/:org/situation/organizations`, right `org:member`; 06-web.md section 4.0, calm pages ADR-796 C4): the full list
// the link "In other organizations" (`ElsewhereLink`) leads to, of the situation the address names
// (`?show=`) or of the open tasks of the view by person (`?by=person`), in the sub-page shell with the way back to that
// view and the shared windowed list (`home.situation.organizations`). A search finds an organization by its name; the
// order is the hub's, the most tasks first or by name. The numbers are the hub's (`useAcross`), a row leads to the same
// view of its organization. A first read that failed says so with its reason and "Reload", never "Loading".
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/mainagent';
import { useMemo } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { refreshAcross } from '../../../core/attention/load';
import { shownTile } from '../../../core/attention/tiles';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText } from '../../calm/orders';
import { ReadState } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOrgNames } from '../../subscriptions/orgNames';
import { BY_PERSON, type Elsewhere, elsewhereKey, elsewhereOf, ElsewhereRow } from './Elsewhere';
import { useAcross } from './Overview';

export function HomeElsewhereScreen() {
  const { org } = useParams() as { readonly org: string };
  const [search] = useSearchParams();
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const across = useAcross();
  const failure = useStore((state) => state.attention.acrossCode, app.store);
  const show = search.get('by') === 'person' ? null : shownTile(search.get('show'));
  const items = useMemo(() => elsewhereOf(org, across, show === null ? BY_PERSON : { show }), [org, across, show]);
  const names = useOrgNames(useMemo(() => items.map((item) => item.org), [items]));
  const text = useMemo(() => {
    const known = new Map(names);
    // `useOrgNames` names every organization it is asked for, '' while the name is not known
    return (item: Elsewhere): string => known.get(item.org)!;
  }, [names]);
  const sorts = useMemo<readonly SortDef<Elsewhere>[]>(
    () => [
      { id: 'newest', label: t('attention.overview.elsewhere.sort.newest'), compare: asGiven },
      { id: 'count', label: t('attention.overview.elsewhere.sort.count'), compare: (a, b) => b.count - a.count },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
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
        <p className="text-sm text-gray-700" data-testid="home.elsewhere.of" data-of={show ?? 'open'}>
          {t(`attention.overview.${show ?? 'open'}`)}
        </p>
      }
      listId="home.situation.organizations"
      items={items}
      getKey={elsewhereKey}
      Row={ElsewhereRow}
      text={text}
      searchLabel={t('attention.overview.elsewhere.search')}
      searchPlaceholder={t('attention.overview.elsewhere.search')}
      sorts={sorts}
      ready={across !== null}
      empty={
        across === null ? (
          <ReadState
            read={{ answer: across, error: failure, reload: () => refreshAcross(app.tasks) }}
            failed="attention.overview.elsewhere.failed"
            loading="attention.loading"
            testId="home.elsewhere"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="home.elsewhere.empty">
            {t('attention.overview.elsewhere.empty')}
          </p>
        )
      }
    />
  );
}
