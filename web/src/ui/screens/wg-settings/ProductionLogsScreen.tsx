// Every log query of a workgroup, the list page `/o/:org/w/:wg/settings/logs` below its settings (ADR-775 section 3,
// 06-web.md section 12.8b): the record newest first, read page by page as the list is scrolled.
import { useParams } from 'react-router-dom';
import type { LogQuery } from '../../../core/wg-settings/productionLogs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { sameValue } from '../members/lists';
import { queryAttributes, queryKey, QueryRow, useProductionLogs } from './logs';
import { wgSettingsPath } from './paths';

const NO_ROWS: readonly LogQuery[] = [];

export function ProductionLogsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t, error } = useI18n();
  const { list, code } = useProductionLogs(wg);
  return (
    <FullListPage<LogQuery>
      listId="wg-settings.logs"
      title={t('wg-settings.logs.queries')}
      back={{ to: wgSettingsPath(org, wg), label: t('wg-settings.title') }}
      {...(code !== null && {
        intro: (
          <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.logs.failed">
            {error(code).title}
          </p>
        ),
      })}
      items={list.rows ?? NO_ROWS}
      getKey={queryKey}
      Row={QueryRow}
      same={sameValue}
      rowAttributes={queryAttributes}
      ready={list.rows !== null}
      empty={
        list.rows === null ? (
          code === null && <p data-testid="wg-settings.logs.loading">{t('wg-settings.logs.loading')}</p>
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
