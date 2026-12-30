// Every log query of a workgroup, the list page `/o/:org/w/:wg/settings/logs` below its settings (ADR-775 section 3,
// 06-web.md section 12.8b): the record newest or oldest first, read page by page as the list is scrolled. The search
// covers the text and the outcome of a query and stays in the page, because the text of a query may name a person.
import { useCallback } from 'react';
import { useParams } from 'react-router-dom';
import type { LogQuery } from '../../../core/wg-settings/productionLogs';
import { FullListPage } from '../../calm/FullListPage';
import { ListFailed } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { sameValue } from '../members/lists';
import { useListSorts } from '../task/work/sorts';
import { queryAttributes, queryKey, QueryRow, useProductionLogs } from './logs';
import { wgSettingsPath } from './paths';

const NO_ROWS: readonly LogQuery[] = [];

export function ProductionLogsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t } = useI18n();
  const { list } = useProductionLogs(wg);
  const rows = list.rows ?? NO_ROWS;
  const sorts = useListSorts(rows, queryKey, { given: 'newest', back: true }, list.paging);
  const text = useCallback((row: LogQuery) => `${row.query} ${row.outcome ?? t('wg-settings.logs.running')}`, [t]);
  return (
    <FullListPage<LogQuery>
      listId="wg-settings.logs"
      title={t('wg-settings.logs.queries')}
      back={{ to: wgSettingsPath(org, wg), label: t('wg-settings.title') }}
      {...(list.code !== null && {
        intro: <ListFailed code={list.code} reload={list.reload} testId="wg-settings.logs.failed" />,
      })}
      searchLabel={t('wg-settings.logs.search')}
      searchPlaceholder={t('wg-settings.logs.search')}
      text={text}
      localSearch
      sorts={sorts}
      items={rows}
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
