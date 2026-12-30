// Every log query of a workgroup, the list page `/o/:org/w/:wg/settings/logs` below its settings (ADR-775 section 3,
// 06-web.md section 12.8b): the record newest first, read page by page as the list is scrolled. The hub turns the order
// round, searches the text of the queries and filters by the outcome (`useHubView`).
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type LogQuery, OUTCOMES } from '../../../core/wg-settings/productionLogs';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { ListFailed } from '../../calm/ReadState';
import { useHubView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import { sameValue } from '../members/lists';
import { outcomeText, queryAttributes, queryKey, QueryRow, useProductionLogs } from './logs';
import { wgSettingsPath } from './paths';

const NO_ROWS: readonly LogQuery[] = [];

export function ProductionLogsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t } = useI18n();
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: 'outcome',
        label: t('wg-settings.logs.outcome'),
        options: OUTCOMES.map((value) => ({ value, label: outcomeText(t, value) })),
      },
    ],
    [t],
  );
  const asked = useHubView<LogQuery>(true, filters);
  const { list } = useProductionLogs(wg, undefined, asked);
  return (
    <FullListPage<LogQuery>
      {...asked.controls}
      searchLabel={t('wg-settings.logs.search')}
      searchPlaceholder={t('wg-settings.logs.search')}
      uncounted={asked.controls.byHub.narrowed && list.total === null}
      listId="wg-settings.logs"
      title={t('wg-settings.logs.queries')}
      back={{ to: wgSettingsPath(org, wg), label: t('wg-settings.title') }}
      {...(list.code !== null && {
        intro: <ListFailed code={list.code} reload={list.reload} testId="wg-settings.logs.failed" />,
      })}
      items={list.rows ?? NO_ROWS}
      getKey={queryKey}
      Row={QueryRow}
      same={sameValue}
      rowAttributes={queryAttributes}
      ready={list.rows !== null}
      empty={
        list.rows === null ? (
          list.code === null && <p data-testid="wg-settings.logs.loading">{t('wg-settings.logs.loading')}</p>
        ) : (
          <p className="text-sm text-gray-700" data-testid="wg-settings.logs.none">
            {t('wg-settings.logs.none')}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="wg-settings.logs.all"
    />
  );
}
