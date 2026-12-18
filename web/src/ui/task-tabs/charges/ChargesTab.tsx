// Tab "Costs" of a task (12-billing.md sections 6 and 9, ADR-062 section 7): the charges of the task per session -
// model tokens and VM runtime - the total and, when the hub sends it, the consumption per person (ADR-083)
// (`GET /v1/tasks/{task}/charges`), read when the tab opens. The sessions
// are a `WindowedList` (ADR-086 section 1) over the hub's list read page by page, newest first ("Load more",
// `usePagedList`); a hub without paging answers the whole list and says when its cap cut it.
import { BUTTON, CARD, CARD_BODY, CARD_HEAD, CARD_TITLE } from '../../screens/task/look';
import { useCallback, useState } from 'react';
import {
  formatRuntime,
  formatUsd,
  loadTaskChargesPage,
  type PersonConsumption,
  type SessionCharges,
} from '../../../core/billing/billing';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { MAX_ROWS, PAGE, sameValue } from '../../screens/members/lists';
import { PagedNotes } from '../../screens/members/PagedNotes';
import { usePagedList } from '../../screens/members/usePagedList';
import { useAppEnv } from '../../shell/context';
import { useReason } from '../../settings/sections/github/reason';
import { PeopleUsage } from '../people';

const NO_ROWS: readonly SessionCharges[] = [];

const sessionKey = (row: SessionCharges) => row.sessionId;

function SessionRow({ item: row }: RowProps<SessionCharges>) {
  const { t, locale } = useI18n();
  return (
    <>
      {t('billing.task.session', {
        session: row.sessionId.slice(0, 8),
        tokens: formatUsd(row.tokensMicroUsd, locale),
        count: row.tokens.toLocaleString(locale),
        runtime: formatUsd(row.runtimeMicroUsd, locale),
        duration: formatRuntime(row.runtimeMs),
      })}
    </>
  );
}

export function ChargesTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  // the total of the whole task, from its newest page (read before the rows are shown)
  const [total, setTotal] = useState(0);
  const [people, setPeople] = useState<readonly PersonConsumption[] | null>(null);
  const [reload, setReload] = useState(0);
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadTaskChargesPage(app.tasks, taskId, before);
      if (before === null) {
        setTotal(page.totalMicroUsd!);
        setPeople(page.people);
      }
      return page;
    },
    [app, taskId],
  );
  const list = usePagedList(read, sessionKey, reload);
  const rows = list.rows ?? NO_ROWS;
  return (
    <div className="flex min-w-0 flex-col gap-6" data-testid="charges.tab">
      {/* the design's card "Costs": its total in its head, the sessions as its rows */}
      <section className={CARD} aria-labelledby={`${orgId}-charges`}>
        <div className={CARD_HEAD}>
          <h2 id={`${orgId}-charges`} className={CARD_TITLE}>
            {t('billing.tab')}
          </h2>
          {rows.length > 0 && (
            <span className="font-mono text-xs text-gray-500" data-testid="charges.total">
              {t('billing.task.total', { amount: formatUsd(total, locale) })}
            </span>
          )}
        </div>
        <div className={CARD_BODY}>
          {list.code !== null && (
            <p role="alert" className="text-sm text-red-800" data-testid="charges.load-failed" data-code={list.code}>
              {t('billing.load-failed', { reason: reason(list.code) })}
            </p>
          )}
          {list.rows !== null && rows.length === 0 && !list.more && (
            <p className="text-sm text-gray-500" data-testid="charges.empty">
              {t('billing.task.empty')}
            </p>
          )}
          <PagedNotes list={list} note="billing.task.truncated" testId="charges" />
          {/* without a row yet the list shows only its "Load more", while the hub has older pages */}
          <WindowedList
            listId="task.charges"
            items={rows}
            getKey={sessionKey}
            Row={SessionRow}
            same={sameValue}
            newest="start"
            page={PAGE}
            maxRows={MAX_ROWS}
            testId="charges.sessions"
            className="flex flex-col gap-2 text-sm"
            rowHeight="sm"
            hasMore={list.paging.hasMore}
            loading={list.paging.loading}
            onLoadMore={list.paging.loadMore}
          />
        </div>
      </section>
      {rows.length > 0 && people !== null && (
        <section className={CARD} aria-labelledby={`${orgId}-charges-people`}>
          <div className={CARD_HEAD}>
            <h2 id={`${orgId}-charges-people`} className={CARD_TITLE}>
              {t('billing.task.people')}
            </h2>
          </div>
          <div className={CARD_BODY}>
            <PeopleUsage org={orgId} rows={people} testId="charges.people" />
          </div>
        </section>
      )}
      <button
        type="button"
        className={`${BUTTON} self-start`}
        onClick={() => setReload((n) => n + 1)}
        data-testid="charges.reload"
      >
        {t('billing.reload')}
      </button>
    </div>
  );
}
