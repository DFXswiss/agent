// Every person of the cost monitoring (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/people`): the full list
// of the overview's people (`?part=people`, read on page by page while it is scrolled), in the hub's order, with the
// period of the overview kept in the address, a search by name (in the rows the page holds: the hub reads no name) and
// the hub's orders (`people_sort`: computed or real costs, number of tasks). Each row leads to the person's
// page.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { type PersonCosts, PEOPLE_SORTS, type PeopleSort, partTarget, readPeople } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  type PersonItem,
  personAttributes,
  personKey,
  PersonRow,
  personText,
  useHubSort,
  usePeople,
  PersonHead,
} from './lists';
import { CostBar, costsPath, ReadState, StaleFailure } from './parts';
import { useCostList, useCostPeriod } from './useCosts';

const userOf = (row: PersonCosts): string => row.userId;

export function CostsPeopleScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<PersonItem, PeopleSort>(PEOPLE_SORTS);
  const read = useCostList(
    state.query,
    (query, before) => partTarget(org, null, query, 'people', order.sort, before),
    readPeople,
    userOf,
  );
  const people = usePeople(org, read.rows, state.search);
  return (
    <FullListPage<PersonItem>
      title={t('costs.people.page')}
      back={{ to: `${costsPath(org)}${state.search}`, label: t('costs.title') }}
      listId="costs.people"
      items={people.items}
      getKey={personKey}
      Row={PersonRow}
      rowAttributes={personAttributes}
      text={personText}
      searchLabel={t('costs.people.search')}
      ready={read.answer !== null}
      tableHead={<PersonHead />}
      page={50}
      hasMore={read.hasMore}
      loading={read.loadingMore}
      failed={read.error !== null}
      onLoadMore={read.loadMore}
      intro={
        <>
          <CostBar
            org={org}
            current="people"
            state={state}
            bucket={null}
            refused={read.refused}
            reload={read.reload}
          />
          <StaleFailure read={read} />
        </>
      }
      empty={
        read.answer === null ? (
          <ReadState read={read} asked={state.query !== null} />
        ) : (
          <p className="text-gray-700" data-testid="costs.empty">
            {t('costs.empty')}
          </p>
        )
      }
      testId="costs.people.page"
    />
  );
}
