// Every model of the cost monitoring's token costs (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/models`):
// the full list of the overview's "Tokens by model", which shows the first five. The hub's `models` of the period in
// the hub's order (`models_sort`: computed or real costs, tokens; the client orders nothing), each with the computed
// amount, the hub's share as a bar, the real amount and the tokens; a search by the model's name in the rows the page
// holds; the period of the overview kept in the address.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { MODEL_SORTS, type ModelRow, type ModelSort } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { modelAttributes, ModelLine, useHubSort, ModelHead } from './lists';
import { CostBar, costsPath, modelKey, ReadState, StaleFailure, Truncated } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

export function CostsModelsScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<ModelRow, ModelSort>(MODEL_SORTS);
  const read = useCostOverview(org, state.query, 'models', order.sort);
  const answer = read.answer;
  const unknown = t('costs.models.unknown');
  return (
    <FullListPage<ModelRow>
      title={t('costs.models.page')}
      back={{ to: `${costsPath(org)}${state.search}`, label: t('costs.title') }}
      listId="costs.models"
      items={answer?.models ?? []}
      getKey={modelKey}
      Row={ModelLine}
      rowAttributes={modelAttributes}
      text={(row) => row.modelId ?? unknown}
      searchLabel={t('costs.models.search')}
      ready={answer !== null}
      tableHead={<ModelHead />}
      page={50}
      intro={
        <>
          <CostBar
            org={org}
            current="models"
            state={state}
            bucket={answer?.bucket ?? null}
            refused={read.refused}
            reload={read.reload}
          />
          <StaleFailure read={read} />
          {answer?.modelsTruncated === true && <Truncated cap={answer.limits.models} testId="costs.models.truncated" />}
        </>
      }
      empty={
        answer === null ? (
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
