// Every model of one person's token costs (ADR-1010, 06-web.md section 9.3, route
// `/o/:org/costs/people/:user/models`): the full list of the person page's "Tokens by model", which shows the first
// five. The hub's `models` of the person in the period in the hub's order (`models_sort` of the person route: computed
// or real costs, tokens; the client orders nothing), each with the computed amount, the hub's share as a bar, the real
// amount and the tokens; a search by the model's name in the rows the page holds; the period kept in the address.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { MODEL_SORTS, type ModelRow, type ModelSort } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { modelAttributes, ModelLine, useHubSort, ModelHead } from './lists';
import { costsPath, modelKey, PeriodBar, ReadState, StaleFailure, Truncated, usePersonName } from './parts';
import { useCostPerson, useCostPeriod } from './useCosts';

export function CostsPersonModelsScreen() {
  const { org, user } = useParams() as { org: string; user: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<ModelRow, ModelSort>(MODEL_SORTS);
  const read = useCostPerson(org, user, state.query, null, order.sort);
  const name = usePersonName(org)(user);
  const answer = read.answer;
  const unknown = t('costs.models.unknown');
  return (
    <FullListPage<ModelRow>
      title={t('costs.models.person', { name })}
      back={{
        to: `${costsPath(org)}/people/${encodeURIComponent(user)}${state.search}`,
        label: t('costs.person.title', { name }),
      }}
      listId="costs.person.models"
      items={answer?.models ?? []}
      getKey={modelKey}
      Row={ModelLine}
      rowAttributes={modelAttributes}
      text={(row) => row.modelId ?? unknown}
      searchLabel={t('costs.models.search')}
      sorts={order.sorts}
      ready={answer !== null}
      tableHead={<ModelHead />}
      page={50}
      intro={
        <>
          <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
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
      testId="costs.person.models.page"
    />
  );
}
