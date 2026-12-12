// Every model of the cost monitoring's token costs (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/models`):
// the full list of the overview's "Tokens by model", which shows the first five. The hub's `models` of the period in
// the hub's order (`models_sort`: computed or real costs, tokens; the client orders nothing), each with the computed
// amount, the hub's share as a bar, the real amount and the tokens; a search by the model's name in the rows the page
// holds; the period of the overview kept in the address.
import { useParams } from 'react-router-dom';
import { MODEL_SORTS, type ModelRow, type ModelSort } from '../../../core/costs/costs';
import { formatCompact } from '../../../core/i18n';
import { FullListPage } from '../../calm/FullListPage';
import { UsageBar } from '../../calm/UsageBar';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useHubSort } from './lists';
import { costsPath, modelKey, PeriodBar, ReadState, useMoney } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

/** One model: its name, the amounts apart and labeled, the hub's share of the computed token costs, the tokens. */
function ModelLine({ item }: RowProps<ModelRow>) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const name = item.modelId ?? t('costs.models.unknown');
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="costs.model.row">
      <span className="min-w-0 break-words" data-testid="costs.model.name">
        {name}
      </span>
      <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-4 text-sm">
        <span data-testid="costs.row.computed">
          {t('costs.row.computed', { amount: money(item.computedMicroUsd) })}
        </span>
        <span data-testid="costs.row.real">{t('costs.row.real', { amount: money(item.realMicroUsd) })}</span>
        <span className="text-gray-600" data-testid="costs.model.tokens">
          {t('costs.quantities', { tokens: formatCompact(item.tokens, locale) })}
        </span>
        <span className="flex w-28 shrink-0">
          <UsageBar share={item.share} label={t('costs.share.model', { model: name })} testId="costs.model.share" />
        </span>
      </span>
    </div>
  );
}

const modelAttributes = (row: ModelRow) => ({ 'data-model': row.modelId ?? '' });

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
      sorts={order.sorts}
      ready={answer !== null}
      page={50}
      intro={
        <>
          <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
          {answer?.modelsTruncated === true && (
            <p className="text-sm text-gray-600" data-testid="costs.models.truncated">
              {t('costs.models.truncated')}
            </p>
          )}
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
