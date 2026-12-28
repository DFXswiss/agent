// Every row of the account's audit, the list page `/settings/activity` below the page "Account" (11-agent-access.md
// section 7, 06-web.md section 8.3): newest first, read page by page as the list is scrolled.
import '../../../../core/i18n/lazy/agents';
import { FullListPage } from '../../../calm/FullListPage';
import { useI18n } from '../../../i18n';
import { shallowSame } from '../../../screens/audit/select';
import { useReason } from '../github/reason';
import { activityAttributes, type ActivityItem, activityKey, ActivityRow, useActivity } from './activity';

export function SecurityActivityScreen() {
  const { t } = useI18n();
  const reason = useReason();
  const { list, items } = useActivity();
  return (
    <FullListPage<ActivityItem>
      listId="settings.agents.activity"
      title={t('agents.activity.title')}
      back={{ to: '/settings', label: t('shell.page.account-title') }}
      {...(list.code !== null && {
        intro: (
          <p role="alert" data-testid="agents.activity.load-failed" data-code={list.code}>
            {t('agents.activity.load-failed', { reason: reason(list.code) })}
          </p>
        ),
      })}
      items={items}
      getKey={activityKey}
      Row={ActivityRow}
      same={shallowSame}
      rowAttributes={activityAttributes}
      ready={list.rows !== null}
      empty={list.rows !== null && <p data-testid="agents.activity.empty">{t('agents.activity.empty')}</p>}
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="agents.activity.all"
    />
  );
}
