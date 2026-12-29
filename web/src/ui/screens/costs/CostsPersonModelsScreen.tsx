// Every model of one person's token costs (ADR-1010, 06-web.md section 9.3, route
// `/o/:org/costs/people/:user/models`): the full list of the person page's "Tokens by model", which shows the first
// five. The hub's `models` of the person in the period (`?part=models`, read on page by page) in the hub's order (`models_sort` of the person route: computed
// or real costs, tokens; the client orders nothing), each with the computed amount, the hub's share as a bar, the real
// amount and the tokens; a search by the model's name in the rows the page holds; the period kept in the address.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { rowModel } from '../../../core/chat/claude';
import { MODEL_SORTS, type ModelRow, partTarget, readModels } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { modelAttributes, ModelLine, useHubSort, ModelHead } from './lists';
import { costsPath, modelKey, PeriodBar, ReadState, StaleFailure, usePersonName } from './parts';
import { useCostList, useCostPeriod } from './useCosts';

export function CostsPersonModelsScreen() {
  const { org, user } = useParams() as { org: string; user: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const sort = useHubSort(MODEL_SORTS);
  const read = useCostList(
    state.query,
    (query, before) => partTarget(org, user, query, 'models', sort, before),
    readModels,
    modelKey,
  );
  const name = usePersonName(org)(user);
  const unknown = t('costs.models.unknown');
  return (
    <FullListPage<ModelRow>
      title={t('costs.models.person', { name })}
      back={{
        to: `${costsPath(org)}/people/${encodeURIComponent(user)}${state.search}`,
        label: t('costs.person.title', { name }),
      }}
      listId="costs.person.models"
      items={read.rows}
      getKey={modelKey}
      Row={ModelLine}
      rowAttributes={modelAttributes}
      text={(row) => `${rowModel(row, unknown)} ${row.modelId ?? ''}`}
      searchLabel={t('costs.models.search')}
      ready={read.answer !== null}
      tableHead={<ModelHead />}
      page={50}
      hasMore={read.hasMore}
      loading={read.loadingMore}
      failed={read.error !== null}
      onLoadMore={read.loadMore}
      intro={
        <>
          <PeriodBar state={state} bucket={null} refused={read.refused} />
          <StaleFailure read={read} />
        </>
      }
      empty={
        read.answer === null ? (
          <ReadState read={read} asked={state.query !== null} />
        ) : (
          <p className="text-gray-700" data-testid="costs.models.none">
            {t('costs.models.none')}
          </p>
        )
      }
      testId="costs.person.models.page"
    />
  );
}
