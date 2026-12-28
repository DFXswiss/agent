// Tab "Costs" of a task (12-billing.md sections 6 and 9, ADR-062 section 7): the charges of the task per session -
// model tokens and VM runtime - the total and, when the hub sends it, the consumption per person (ADR-083) (`GET
// /v1/tasks/{task}/charges`), read when the tab opens. Beside other content a list shows ten entries: the ten newest
// sessions and the first ten people, the only ones read here, each with "Show all" and the hub's number to its list
// page below the task (`ChargesScreen.tsx`).
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { BUTTON, CARD_BODY } from '../../screens/task/look';
import { useCallback, useRef, useState } from 'react';
import {
  CHARGES_FIRST,
  formatRuntime,
  formatUsd,
  loadTaskChargesPage,
  type PersonConsumption,
  type SessionCharges,
} from '../../../core/billing/billing';
import { COUNTED_MAX } from '../../../core/org/pages';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { PagedNotes } from '../../screens/members/PagedNotes';
import { usePagedList } from '../../screens/members/usePagedList';
import { useAppEnv } from '../../shell/context';
import { useReason } from '../../settings/sections/github/reason';
import { personAttributes, personKey, PersonUsageRow } from '../people';

const NO_ROWS: readonly SessionCharges[] = [];

interface Counts {
  readonly sessions: number | null;
  readonly people: number | null;
}

export const sessionKey = (row: SessionCharges) => row.sessionId;

export function SessionRow({ item: row }: RowProps<SessionCharges>) {
  const { t, locale } = useI18n();
  return (
    <span className="min-w-0 break-words text-sm">
      {t('billing.task.session', {
        session: row.sessionId.slice(0, 8),
        tokens: formatUsd(row.tokensMicroUsd, locale),
        count: row.tokens.toLocaleString(locale),
        runtime: formatUsd(row.runtimeMicroUsd, locale),
        duration: formatRuntime(row.runtimeMs),
      })}
    </span>
  );
}

export function ChargesTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  // the total of the whole task, from its newest page (read before the rows are shown)
  const [total, setTotal] = useState(0);
  const [people, setPeople] = useState<readonly PersonConsumption[] | null>(null);
  // the hub's numbers of the two lists, from the same page
  const [counts, setCounts] = useState<Counts>({ sessions: null, people: null });
  const [reload, setReload] = useState(0);
  // the reads of the newest page: an answer that a newer read replaced changes none of these figures
  const newest = useRef(0);
  const read = useCallback(
    async (before: string | null) => {
      if (before === null) newest.current += 1;
      const asked = newest.current;
      const page = await loadTaskChargesPage(app.tasks, taskId, before, CHARGES_FIRST);
      if (before === null && asked === newest.current) {
        setTotal(page.totalMicroUsd!);
        setPeople(page.people);
        setCounts({ sessions: page.sessionsTotal, people: page.peopleTotal });
      }
      return page;
    },
    [app, taskId],
  );
  const list = usePagedList(read, sessionKey, reload);
  const rows = list.rows ?? NO_ROWS;
  const pages = `/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/charges`;
  return (
    <div className="flex min-w-0 flex-col gap-6" data-testid="charges.tab">
      {/* the design's card "Costs": "Reload" in its head, the total as a quiet line below it, then the sessions */}
      <Card
        title={t('billing.tab')}
        titleId={`${orgId}-charges`}
        headBelow={8}
        tools={
          <button
            type="button"
            className={`${BUTTON} min-h-11 md:min-h-8`}
            onClick={() => setReload((n) => n + 1)}
            data-testid="charges.reload"
          >
            {t('billing.reload')}
          </button>
        }
      >
        <div className={CARD_BODY}>
          {(rows.length > 0 || list.more) && (
            <p className="font-mono text-xs text-gray-500" data-testid="charges.total">
              {t('billing.task.total', { amount: formatUsd(total, locale) })}
            </p>
          )}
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
          <Overview
            total={counts.sessions}
            bound={COUNTED_MAX}
            more={list.more || rows.length > OVERVIEW_LIMIT}
            allTo={pages}
            testId="charges.sessions.overview"
          >
            {rows.length > 0 && (
              <OverviewList
                items={rows}
                getKey={sessionKey}
                Row={SessionRow}
                label={t('billing.task.sessions')}
                framed={false}
                testId="charges.sessions"
              />
            )}
          </Overview>
        </div>
      </Card>
      {rows.length > 0 && people !== null && (
        <Card title={t('billing.task.people')} titleId={`${orgId}-charges-people`} headBelow={16}>
          <div className={CARD_BODY}>
            {people.length === 0 ? (
              <p data-testid="charges.people.empty">{t('billing.usage.empty')}</p>
            ) : (
              <Overview
                total={counts.people}
                bound={COUNTED_MAX}
                more={people.length > OVERVIEW_LIMIT}
                allTo={`${pages}/people`}
                testId="charges.people.overview"
              >
                <OverviewList
                  items={people.map((row) => ({ org: orgId, row }))}
                  getKey={personKey}
                  Row={PersonUsageRow}
                  rowAttributes={personAttributes}
                  label={t('billing.task.people')}
                  framed={false}
                  testId="charges.people"
                />
              </Overview>
            )}
          </div>
        </Card>
      )}
    </div>
  );
}
