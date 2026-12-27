// The full list of "Who used how much" of the monitoring page (08-monitoring.md section 6.3, 06-web.md section 9.1;
// route `/o/:org/monitoring/runner-usage`, feature `device_capacity_charts`, ADR-796 C4): every person of the hub's
// runner usage for the range in the address (`runners_range`, the one the overview was opened with), with the range
// switch, search by name and the order "used most" (the hub's) or by name. The way back leads to the opened overview
// with the same range. Every figure is the hub's; the page only formats it. A failed re-read keeps the rows of the last
// answer and says the failure with its reason and "Reload" above them (`StaleFailure` of `ui/calm/ReadState.tsx`).
import '../../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { DEFAULT_CAPACITY_RANGE, loadRunnerUsage } from '../../../core/monitoring/capacity';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { RangeRow, RunnerPending, RunnersInfo } from './CapacityCharts';
import {
  RUNNERS_RANGE_KEY,
  RUNNERS_READ,
  runnerAttributes,
  type RunnerItem,
  runnerKey,
  RunnerRow,
  runnerText,
  useHubRead,
  useRangeParam,
  useRunnerItems,
} from './capacity-parts';

/** The hub's order: who used most first. */
const byOrder = (a: RunnerItem, b: RunnerItem): number => a.order - b.order;

export function RunnerUsageScreen() {
  const { org } = useParams() as { org: string };
  const { t, locale } = useI18n();
  const [range] = useRangeParam(RUNNERS_RANGE_KEY);
  const read = useHubRead(loadRunnerUsage, org, range.id);
  const usage = read.answer;
  const items = useRunnerItems(org, usage?.people ?? null);
  const sorts = useMemo<readonly SortDef<RunnerItem>[]>(
    () => [
      { id: 'consumed', label: t('monitoring.runners.sort.consumed'), compare: byOrder },
      {
        id: 'name',
        label: t('monitoring.runners.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, locale) || byOrder(a, b),
      },
    ],
    [t, locale],
  );
  const back = `/o/${encodeURIComponent(org)}/monitoring?runners=1${
    range.id === DEFAULT_CAPACITY_RANGE ? '' : `&${RUNNERS_RANGE_KEY}=${range.id}`
  }`;
  return (
    <FullListPage<RunnerItem>
      title={t('monitoring.runners.page.title')}
      info={<RunnersInfo topic={t('monitoring.runners.page.title')} />}
      back={{ to: back, label: t('monitoring.title') }}
      listId="monitoring.runners"
      items={items}
      getKey={runnerKey}
      Row={RunnerRow}
      rowAttributes={runnerAttributes}
      text={runnerText}
      searchLabel={t('monitoring.runners.page.search')}
      sorts={sorts}
      ready={usage !== null}
      intro={
        <>
          <RangeRow testId="monitoring.runners.range" rangeKey={RUNNERS_RANGE_KEY} />
          <StaleFailure read={read} {...RUNNERS_READ} testId="monitoring.runners" />
          <RunnerPending usage={usage} />
        </>
      }
      empty={
        usage === null ? (
          <ReadState read={read} {...RUNNERS_READ} testId="monitoring.runners" />
        ) : (
          <p className="text-gray-700" data-testid="monitoring.runners.empty">
            {t('monitoring.runners.empty')}
          </p>
        )
      }
      testId="monitoring.runners.page"
    />
  );
}
