// The newest audit rows of one task (06-web.md section 9.2) under the filters of the tab, at most ten, with the link to
// the list page of the audit, which takes the task and the filters along. The hub's answer names no number of the rows
// of a task, so the link has none.
import type { TaskTabProps } from '../../registries/task-tabs';
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { type AuditItem, attributes, keyOf, useAuditColumns, useAuditView } from '../../screens/audit/AuditView';

export function AuditTab({ orgId, taskId }: TaskTabProps) {
  const { t } = useI18n();
  const { query, items, more, filterCard, failure, none } = useAuditView(orgId, taskId, OVERVIEW_LIMIT);
  const columns = useAuditColumns();
  return (
    <div className="flex min-w-0 flex-col gap-4 md:gap-6" data-testid="audit.view">
      {filterCard}
      {failure}
      <Overview more={more} allTo={`/o/${encodeURIComponent(orgId)}/audit?${query}`} testId="audit.newest">
        {/* no number beside the card's title: only the newest rows stand here (rule E-58) */}
        <Card testId="audit.log">
          {items.length === 0 ? (
            <div className="px-4 pb-4">{none}</div>
          ) : (
            <ResponsiveTable<AuditItem>
              label={t('audit.title')}
              columns={columns}
              rows={items}
              getKey={keyOf}
              rowAttributes={attributes}
              listId="task.audit"
              testId="audit.rows"
            />
          )}
        </Card>
      </Overview>
    </div>
  );
}
