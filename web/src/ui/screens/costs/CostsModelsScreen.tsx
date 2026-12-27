// Every model of the cost monitoring's token costs (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/models`):
// the full list of the overview's "Tokens by model", which shows the first ones. The hub's `models` of the period
// (`?part=models`, read on page by page while it is scrolled) in the hub's order (`models_sort`: computed or real costs, tokens; the client orders nothing), each with the computed
// amount, the hub's share as a bar, the real amount and the tokens; a search by the model's name in the rows the page
// holds; the period of the overview kept in the address.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { MODEL_SORTS, type ModelRow, type ModelSort, partTarget, readModels } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { modelAttributes, ModelLine, useHubSort, ModelHead } from './lists';
import { CostBar, costsPath, modelKey, ReadState, StaleFailure } from './parts';
import { useCostList, useCostPeriod } from './useCosts';

export function CostsModelsScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<ModelRow, ModelSort>(MODEL_SORTS);
  const read = useCostList(
    state.query,
    (query, before) => partTarget(org, null, query, 'models', order.sort, before),
    readModels,
    modelKey,
  );
  const unknown = t('costs.models.unknown');
  return (
    <FullListPage<ModelRow>
      title={t('costs.models.page')}
      back={{ to: `${costsPath(org)}${state.search}`, label: t('costs.title') }}
      listId="costs.models"
      items={read.rows}
      getKey={modelKey}
      Row={ModelLine}
      rowAttributes={modelAttributes}
      text={(row) => row.modelId ?? unknown}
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
          <CostBar
            org={org}
            current="models"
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
          <p className="text-gray-700" data-testid="costs.models.none">
            {t('costs.models.none')}
          </p>
        )
      }
      testId="costs.models.page"
    />
  );
}
