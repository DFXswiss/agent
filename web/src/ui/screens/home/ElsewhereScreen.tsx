// Every other organization whose tasks a number of the situations counts (the sub-page
// `/o/:org/situation/organizations`, right `org:member`; 06-web.md section 4.0, calm pages ADR-796 C4): the full list
// whose first ten rows stand behind "In other organizations" (`ElsewhereList`), of the situation the address names
// (`?show=`) or of the open tasks of the view by person (`?by=person`), in the sub-page shell with the way back to that
// view and the shared windowed list (`home.situation.organizations`). The numbers are the hub's (`useAcross`), a row
// leads to the same view of its organization.
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/mainagent';
import { useParams, useSearchParams } from 'react-router-dom';
import { shownTile } from '../../../core/attention/tiles';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { type Elsewhere, elsewhereKey, elsewhereOf, ElsewhereRow } from './Elsewhere';
import { useAcross } from './Overview';

export function HomeElsewhereScreen() {
  const { org } = useParams() as { readonly org: string };
  const [search] = useSearchParams();
  const { t } = useI18n();
  const across = useAcross();
  const of = search.get('by') === 'person' ? 'person' : shownTile(search.get('show'));
  return (
    <FullListPage<Elsewhere>
      title={t('attention.overview.elsewhere.title')}
      back={
        of === 'person'
          ? { to: `/o/${encodeURIComponent(org)}/people`, label: t('mainagent.people.title') }
          : { to: `/o/${encodeURIComponent(org)}/situation?show=${of}`, label: t('home.situations') }
      }
      testId="home.elsewhere"
      intro={
        <p className="text-sm text-gray-700" data-testid="home.elsewhere.of" data-of={of}>
          {t(of === 'person' ? 'attention.overview.open' : `attention.overview.${of}`)}
        </p>
      }
      listId="home.situation.organizations"
      items={elsewhereOf(org, across, of)}
      getKey={elsewhereKey}
      Row={ElsewhereRow}
      ready={across !== null}
      empty={
        <p className="text-sm text-gray-600" data-testid="home.elsewhere.empty">
          {t(across === null ? 'attention.loading' : 'attention.overview.elsewhere.empty')}
        </p>
      }
    />
  );
}
