// Every row of the account's audit, the list page `/settings/activity` below the page "Account" (11-agent-access.md
// section 7, 06-web.md section 8.3): newest first or, by the hub, oldest first, read page by page as the list is
// scrolled.
import '../../../../core/i18n/lazy/agents';
import '../../../../core/i18n/lazy/lists';
import { FullListPage } from '../../../calm/FullListPage';
import { ReadState, StaleFailure } from '../../../calm/ReadState';
import { useHubView } from '../../../calm/useHubView';
import { useI18n } from '../../../i18n';
import { shallowSame } from '../../../screens/audit/select';
import { activityAttributes, type ActivityItem, activityKey, ActivityRow, useActivity } from './activity';

const READ = { failed: 'agents.activity.load-failed', loading: 'lists.loading', testId: 'agents.activity' } as const;

export function SecurityActivityScreen() {
  const { t } = useI18n();
  const asked = useHubView<ActivityItem>();
  const { list, items, reload } = useActivity(undefined, asked);
  const read = { answer: list.rows, error: list.code, reload };
  return (
    <FullListPage<ActivityItem>
      {...asked.controls}
      byHub={{ ...asked.controls.byHub, total: list.total }}
      listId="settings.agents.activity"
      title={t('agents.activity.title')}
      back={{ to: '/settings', label: t('shell.page.account-title') }}
      intro={<StaleFailure read={read} {...READ} />}
      items={items}
      getKey={activityKey}
      Row={ActivityRow}
      same={shallowSame}
      rowAttributes={activityAttributes}
      ready={list.rows !== null}
      empty={
        list.rows === null ? (
          <ReadState read={read} {...READ} />
        ) : (
          <p data-testid="agents.activity.empty">{t('agents.activity.empty')}</p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="agents.activity.all"
    />
  );
}
