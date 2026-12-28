// The full list of "Who used how much" of the monitoring page (08-monitoring.md section 6.3, 06-web.md section 9.1;
// route `/o/:org/monitoring/runner-usage`, feature `device_capacity_charts`, ADR-796 C4): every person of the hub's
// runner usage for the range in the address (`runners_range`, the one the overview was opened with), read page by page
// in the hub's order "used most", with the range switch and search by name. The order by name is one of the whole list:
// while it is chosen, every person is read (`useWholeList`). The way back leads to the opened overview with the same
// range. Every figure is the hub's; the page only formats it. A failed re-read keeps the rows of the last answer and
// says the failure with its reason and "Reload" above them (`StaleFailure` of `ui/calm/ReadState.tsx`).
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  DEFAULT_CAPACITY_RANGE,
  loadRunnerUsage,
  type RunnerPerson,
  type RunnerUsage as RunnerUsageAnswer,
} from '../../../core/monitoring/capacity';
import { LIMIT, type ListPage } from '../../../core/org/pages';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useWholeList } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { usePagedList } from '../members/usePagedList';
import { RangeRow, RunnerPending, RunnersInfo } from './CapacityCharts';
import {
  RUNNERS_RANGE_KEY,
  RUNNERS_READ,
  runnerAttributes,
  type RunnerItem,
  runnerKey,
  RunnerRow,
  runnerText,
  useRangeParam,
  useRunnerItems,
} from './capacity-parts';
import { POLL_MS } from './view';

/** The hub's order: who used most first. */
const byOrder = (a: RunnerItem, b: RunnerItem): number => a.order - b.order;

const personKey = (person: RunnerPerson): string => person.userId;

/** The people of `org` over `range` page by page, read again every `POLL_MS`, with the newest answer (its window and
 *  what is still being computed). */
function useRunnerPages(org: string, range: string) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const [newest, setNewest] = useState<RunnerUsageAnswer | null>(null);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, reload, POLL_MS);
  const read = useCallback(
    async (before: string | null): Promise<ListPage<RunnerPerson>> => {
      const usage = await loadRunnerUsage(app.tasks, org, range, before, LIMIT);
      setNewest(usage);
      return {
        rows: [...usage.people],
        nextBefore: usage.nextBefore,
        truncated: false,
        total: usage.total.people,
      };
    },
    [app, org, range],
  );
  const pages = usePagedList(read, personKey, turn);
  // the newest answer belongs to the rows only while there are some: a new range starts without rows
  return { pages, usage: pages.rows === null ? null : newest, reload };
}

export function RunnerUsageScreen() {
  const { org } = useParams() as { org: string };
  const { t, locale } = useI18n();
  const [range] = useRangeParam(RUNNERS_RANGE_KEY);
  const { pages, usage, reload } = useRunnerPages(org, range.id);
  const read = { answer: usage, error: pages.code, reload };
  const { hasMore, loading, failed, loadMore } = pages.paging;
  const items = useRunnerItems(org, pages.rows);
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
  useWholeList(sorts, pages.paging);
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
      hasMore={hasMore}
      loading={loading}
      failed={failed}
      onLoadMore={loadMore}
      testId="monitoring.runners.page"
    />
  );
}
