// "Security activity" of the page "Account" (11-agent-access.md section 7, `activity.tsx`): the newest ten rows of the
// account's audit, and the way to the list page of all of them (`SecurityActivityScreen.tsx`).
import '../../../../core/i18n/lazy/agents';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { useReason } from '../github/reason';
import { ACTIVITY_PATH, activityAttributes, activityKey, ActivityRow, useActivity } from './activity';

export function SecurityActivity() {
  const { t } = useI18n();
  const reason = useReason();
  const { list, items } = useActivity(OVERVIEW_LIMIT);
  return (
    // the card's heading names the section (the settings page draws it)
    <section className="flex flex-col gap-2" aria-label={t('agents.activity.title')} data-testid="agents.activity">
      {list.code !== null && (
        <p role="alert" data-testid="agents.activity.load-failed" data-code={list.code}>
          {t('agents.activity.load-failed', { reason: reason(list.code) })}
        </p>
      )}
      {list.rows !== null &&
        (items.length === 0 ? (
          <p data-testid="agents.activity.empty">{t('agents.activity.empty')}</p>
        ) : (
          <Overview total={list.total} more={list.more} allTo={ACTIVITY_PATH} testId="agents.activity.newest">
            <OverviewList
              items={items}
              getKey={activityKey}
              Row={ActivityRow}
              label={t('agents.activity.title')}
              rowAttributes={activityAttributes}
              framed={false}
              testId="agents.activity.rows"
            />
          </Overview>
        ))}
    </section>
  );
}
